"""Blender 渲染任务：角色注册、manifest、资源租约与 headless 渲染。

职责边界（见 记录/绘画-建模-动画串联规划-20261127.md 的 P0）：
- 角色注册与 character_id 发行；
- 每个渲染任务一个 manifest（角色、VRM 哈希、参数、输出）；
- 通过 task_registry 声明 blender_render 的 GPU 独占资源；
- 调用 Blender headless 渲染，记录冷启动与单帧耗时。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

import config
import database
import task_registry
import task_resources

KIND = "blender_render"
SCRIPTS_DIR = Path(config.BLENDER_JOBS_DIR).parent / "blender_scripts"
SCRIPT_PATH = SCRIPTS_DIR / "render_scene.py"

_RENDER_LOCK = threading.Lock()


# ---------------------------------------------------------------- 角色注册

def _slugify(name: str) -> str:
    """把角色名转成受控 slug：小写字母、数字、下划线。"""
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", (name or "").strip()).strip("_").lower()
    return slug or "character"


def _ensure_data_dirs() -> None:
    Path(config.BLENDER_JOBS_DIR).mkdir(parents=True, exist_ok=True)
    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def load_characters() -> list[dict]:
    """读取角色注册表。"""
    data = _load_json(Path(config.CHARACTERS_PATH), {"characters": []})
    return list(data.get("characters") or [])


def _save_characters(characters: list[dict]) -> None:
    path = Path(config.CHARACTERS_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"characters": characters}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def get_character(character_id: str) -> dict | None:
    for item in load_characters():
        if str(item.get("character_id")) == character_id:
            return item
    return None


def register_character(name: str, work: str = "", vrm_path: str = "", note: str = "") -> dict:
    """注册角色；character_id 用受控 slug，重名时追加序号。"""
    characters = load_characters()
    base = _slugify(name)
    existing = {str(item.get("character_id")) for item in characters}
    character_id = base
    index = 2
    while character_id in existing:
        character_id = f"{base}_{index}"
        index += 1
    item = {
        "character_id": character_id,
        "name": name.strip(),
        "work": work.strip(),
        "note": note.strip(),
        "vrm_path": vrm_path.strip(),
        "vrm_sha256": file_sha256(vrm_path) if vrm_path else "",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    characters.append(item)
    _save_characters(characters)
    # 同步进资产库（characters / character_assets），源 VRM 不覆盖、按哈希去重
    database.upsert_character(
        item["character_id"],
        item["name"],
        item["work"],
        item["vrm_path"],
        item["vrm_sha256"],
        metadata={"note": item["note"]},
    )
    if item["vrm_path"]:
        database.register_character_asset(
            item["character_id"],
            "vrm",
            item["vrm_path"],
            item["vrm_sha256"],
            version="1",
            metadata={"name": item["name"], "work": item["work"]},
        )
    return item


def sync_characters_to_db() -> int:
    """把 characters.json 里的角色补进资产库（幂等，供旧数据迁移）。"""
    count = 0
    for item in load_characters():
        vrm_path = str(item.get("vrm_path") or "")
        vrm_sha = str(item.get("vrm_sha256") or "")
        if vrm_path and not vrm_sha:
            vrm_sha = file_sha256(vrm_path)
        database.upsert_character(
            str(item.get("character_id") or ""),
            str(item.get("name") or ""),
            str(item.get("work") or ""),
            vrm_path,
            vrm_sha,
            metadata={"note": str(item.get("note") or "")},
        )
        if vrm_path:
            database.register_character_asset(
                str(item.get("character_id") or ""),
                "vrm",
                vrm_path,
                vrm_sha,
                version="1",
                metadata={"name": str(item.get("name") or ""), "work": str(item.get("work") or "")},
            )
        count += 1
    return count


def file_sha256(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- 任务与 manifest

def new_job_id() -> str:
    return uuid.uuid4().hex


def job_dir(job_id: str) -> Path:
    return Path(config.BLENDER_JOBS_DIR) / job_id


def manifest_path(job_id: str) -> Path:
    return job_dir(job_id) / "manifest.json"


def load_manifest(job_id: str) -> dict | None:
    return _load_json(manifest_path(job_id), None)


def _write_manifest(job_id: str, manifest: dict) -> None:
    path = manifest_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _validate_payload(payload: dict) -> dict:
    """校验渲染请求并补齐默认值。"""
    character_id = str(payload.get("character_id") or "").strip()
    character = get_character(character_id) if character_id else None
    vrm_path = str(payload.get("vrm_path") or (character or {}).get("vrm_path") or "").strip()
    if not vrm_path:
        raise ValueError("缺少 VRM 路径：请传 character_id 或 vrm_path")
    if not Path(vrm_path).is_file():
        raise ValueError(f"VRM 文件不存在：{vrm_path}")

    shots_raw = payload.get("shots") or []
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("shots 不能为空")
    if len(shots_raw) > 96:
        raise ValueError("shots 最多 96 个")

    resolution = payload.get("resolution") or [1080, 1920]
    if not isinstance(resolution, list) or len(resolution) != 2:
        raise ValueError("resolution 必须是 [宽, 高]")
    width, height = int(resolution[0]), int(resolution[1])
    if width < 64 or height < 64 or width > 4096 or height > 4096:
        raise ValueError("resolution 超出范围（64~4096）")

    pose = payload.get("pose") or []
    if not isinstance(pose, list):
        raise ValueError("pose 必须是数组")
    normalized_pose = []
    for item in pose:
        if not isinstance(item, dict):
            raise ValueError("pose 项必须是对象")
        bone = str(item.get("bone") or "").strip()
        if not bone:
            raise ValueError("pose 项缺少 bone")
        normalized_pose.append(
            {
                "bone": bone,
                "axis": str(item.get("axis") or "Y").upper(),
                "degrees": float(item.get("degrees") or 0),
            }
        )

    style = str(payload.get("style") or "realistic").strip().lower()
    if style not in {"realistic", "toon"}:
        raise ValueError("style 只支持 realistic 或 toon")

    return {
        "character_id": character_id,
        "vrm_path": vrm_path,
        "vrm_sha256": str((character or {}).get("vrm_sha256") or "") or file_sha256(vrm_path),
        "resolution": [width, height],
        "samples": int(payload.get("samples") or 1),
        "style": style,
        "pose": normalized_pose,
        "shots": shots_raw,
    }


def start_render(payload: dict, *, blocking: bool = False) -> dict:
    """创建渲染任务并返回 manifest。资源冲突时抛 ResourceConflictError。"""
    _ensure_data_dirs()
    validated = _validate_payload(payload)
    job_id = new_job_id()
    directory = job_dir(job_id)
    directory.mkdir(parents=True, exist_ok=True)
    images_dir = directory / "images"
    images_dir.mkdir(exist_ok=True)

    manifest = {
        "job_id": job_id,
        "kind": KIND,
        "character_id": validated["character_id"],
        "vrm_path": validated["vrm_path"],
        "vrm_sha256": validated["vrm_sha256"],
        "resolution": validated["resolution"],
        "samples": validated["samples"],
        "style": validated["style"],
        "pose": validated["pose"],
        "shots": validated["shots"],
        "status": "running",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "outputs": [],
        "timing": {},
        "error": None,
    }
    _write_manifest(job_id, manifest)

    task_registry.register(
        KIND,
        job_id,
        payload={"character_id": manifest["character_id"], "vrm_sha256": manifest["vrm_sha256"]},
        total=len(validated["shots"]),
        resources=task_resources.for_kind(KIND),
    )

    if blocking:
        _run_render(job_id, manifest)
    else:
        thread = threading.Thread(
            target=_run_render,
            args=(job_id, manifest),
            daemon=True,
            name=f"blender-render-{job_id[:8]}",
        )
        thread.start()
    return load_manifest(job_id) or manifest


# ---------------------------------------------------------------- 渲染执行

def _ensure_script() -> None:
    """把最新的渲染脚本写到磁盘（脚本内容随后台代码更新）。"""
    _ensure_data_dirs()
    script = SCRIPTS_DIR / "render_scene.py"
    script.write_text(_RENDER_SCRIPT, encoding="utf-8")


def _nvidia_memory_peak(stop: threading.Event, samples: list[int]) -> None:
    """渲染期间轮询 nvidia-smi 记录显存峰值（MB）。"""
    while not stop.is_set():
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in out.stdout.splitlines():
                line = line.strip()
                if line.isdigit():
                    samples.append(int(line))
        except (OSError, subprocess.SubprocessError):
            return
        stop.wait(0.5)


def _run_render(job_id: str, manifest: dict) -> None:
    with _RENDER_LOCK:
        try:
            _ensure_script()
            params_path = job_dir(job_id) / "params.json"
            params_path.write_text(
                json.dumps(
                    {
                        "vrm_path": manifest["vrm_path"],
                        "resolution": manifest["resolution"],
                        "samples": manifest["samples"],
                        "style": manifest.get("style") or "realistic",
                        "pose": manifest["pose"],
                        "shots": manifest["shots"],
                        "out_dir": str(job_dir(job_id) / "images"),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            stop = threading.Event()
            samples: list[int] = []
            sampler = threading.Thread(
                target=_nvidia_memory_peak, args=(stop, samples), daemon=True
            )
            sampler.start()
            started = time.time()
            proc = subprocess.run(
                [
                    str(config.BLENDER_EXE),
                    "--background",
                    "--python",
                    str(SCRIPTS_DIR / "render_scene.py"),
                    "--",
                    str(params_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            elapsed = round(time.time() - started, 2)
            stop.set()
            sampler.join(timeout=2)

            result = None
            for line in (proc.stdout or "").splitlines():
                if line.startswith("RESULT_JSON "):
                    result = json.loads(line[len("RESULT_JSON ") :])
            if proc.returncode != 0 or result is None:
                tail = (proc.stderr or proc.stdout or "")[-800:]
                raise RuntimeError(f"Blender 渲染失败（exit={proc.returncode}）：{tail}")

            outputs = []
            for item in result.get("renders", []):
                name = Path(str(item.get("file") or "")).name
                outputs.append(
                    {
                        "file": name,
                        "seconds": item.get("seconds"),
                        "url": f"/api/blender/jobs/{job_id}/images/{name}",
                    }
                )

            manifest = load_manifest(job_id) or manifest
            manifest.update(
                {
                    "status": "done",
                    "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "outputs": outputs,
                    "timing": {
                        "wall_seconds": elapsed,
                        "import_seconds": result.get("import_seconds"),
                        "first_render_seconds": result.get("first_render_seconds"),
                        "render_seconds": [item.get("seconds") for item in result.get("renders", [])],
                        "gpu_memory_peak_mb": max(samples) if samples else None,
                    },
                }
            )
            _write_manifest(job_id, manifest)
            task_registry.finish(KIND, job_id, "done")
        except Exception as exc:
            manifest = load_manifest(job_id) or manifest
            manifest["status"] = "error"
            manifest["error"] = str(exc)[-1200:]
            _write_manifest(job_id, manifest)
            task_registry.finish(KIND, job_id, "error", str(exc)[-1000:])


_RENDER_SCRIPT = '''"""Blender headless 渲染脚本：读取 params.json，导入 VRM、摆姿势、逐张渲染。"""
import json
import sys
import time

import bpy
from mathutils import Vector

params_path = sys.argv[-1]
with open(params_path, "r", encoding="utf-8") as fh:
    params = json.load(fh)

for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

started = time.time()
bpy.ops.import_scene.vrm(filepath=params["vrm_path"])
import_seconds = round(time.time() - started, 3)

arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
if arm is not None:
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    bpy.ops.object.mode_set(mode="POSE")
    for item in params.get("pose") or []:
        pb = arm.pose.bones.get(item["bone"])
        if pb is None:
            continue
        import mathutils
        rotation = mathutils.Matrix.Rotation(
            __import__("math").radians(float(item["degrees"])), 4, item["axis"]
        )
        pb.matrix = rotation @ pb.matrix
        bpy.context.view_layer.update()
    # VRM 的 forearm.twist 是袖子等部位的主权重骨，未被驱动时袖子会留在原处撕裂；
    # 这里让它跟随对应 forearm 骨的变换。
    for side in ("L", "R"):
        src = arm.pose.bones.get("forearm." + side)
        dst = arm.pose.bones.get("forearm.twist." + side)
        if src is not None and dst is not None:
            dst.matrix = src.matrix
    bpy.context.view_layer.update()
    bpy.ops.object.mode_set(mode="OBJECT")

body_meshes = [
    o for o in bpy.data.objects if o.type == "MESH" and "robo" not in o.name.lower()
]
points = []
for obj in body_meshes:
    for corner in obj.bound_box:
        points.append(obj.matrix_world @ Vector(corner))
if not points:
    raise RuntimeError("没有可渲染的网格")
min_v = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
max_v = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
center_x = (min_v.x + max_v.x) / 2
center_y = (min_v.y + max_v.y) / 2
height = max_v.z - min_v.z

style = params.get("style") or "realistic"
if style == "toon":
    outline = bpy.data.materials.new("ToonOutline")
    outline.use_nodes = True
    ont = outline.node_tree
    ont.nodes.clear()
    oem = ont.nodes.new("ShaderNodeEmission")
    oem.inputs[0].default_value = (0.02, 0.02, 0.03, 1.0)
    oout = ont.nodes.new("ShaderNodeOutputMaterial")
    ont.links.new(oem.outputs[0], oout.inputs["Surface"])
    outline.use_backface_culling = True
    for o in body_meshes:
        omod = o.modifiers.new("ToonOutline", "SOLIDIFY")
        omod.thickness = 0.005
        omod.offset = 1.0
        omod.use_flip_normals = True
        omod.material_offset = len(o.data.materials)
        o.data.materials.append(outline)

world = bpy.data.worlds.new("World") if not bpy.data.worlds else bpy.data.worlds[0]
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg is not None:
    if style == "toon":
        bg.inputs[0].default_value = (1.0, 1.0, 1.0, 1.0)
        bg.inputs[1].default_value = 0.55
    else:
        bg.inputs[0].default_value = (0.80, 0.86, 0.93, 1.0)
        bg.inputs[1].default_value = 0.65
bpy.context.scene.world = world

if style == "toon":
    # 纯白背景球：EEVEE 里自发光材质不参与照明，背景干净且不影响明暗
    bg_mat = bpy.data.materials.new("ToonBackdrop")
    bg_mat.use_nodes = True
    bnt = bg_mat.node_tree
    bnt.nodes.clear()
    bem = bnt.nodes.new("ShaderNodeEmission")
    bem.inputs[0].default_value = (1.0, 1.0, 1.0, 1.0)
    bem.inputs[1].default_value = 1.0
    bout = bnt.nodes.new("ShaderNodeOutputMaterial")
    bnt.links.new(bem.outputs[0], bout.inputs["Surface"])
    bpy.ops.mesh.primitive_uv_sphere_add(radius=20.0, location=(0, 0, 0))
    backdrop = bpy.context.active_object
    backdrop.name = "ToonBackdrop"
    backdrop.data.materials.append(bg_mat)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.flip_normals()
    bpy.ops.object.mode_set(mode="OBJECT")

width, height_px = params["resolution"]
scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = int(width)
scene.render.resolution_y = int(height_px)
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.view_settings.view_transform = "Standard"
scene.render.engine = "BLENDER_EEVEE"

renders = []
first_seconds = None

cam_data = bpy.data.cameras.new("Cam")
cam = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam)
cam_data.sensor_width = 36
scene.camera = cam

lights = []
light_energies = (450, 190, 520) if style == "toon" else (500, 180, 700)
for (name, offset, energy, color), light_energy in zip(
    (
        ("Key", (1.6, -2.4, 2.0), 0, (1.0, 0.97, 0.93)),
        ("Fill", (-2.2, -1.6, 1.2), 0, (0.85, 0.9, 1.0)),
        ("Rim", (-0.5, 2.4, 2.2), 0, (1.0, 0.98, 0.95)),
    ),
    light_energies,
):
    ld = bpy.data.lights.new(name, "AREA")
    ld.energy = light_energy
    ld.size = 2.5 if style == "toon" else 2.0
    ld.color = color
    light = bpy.data.objects.new(name, ld)
    scene.collection.objects.link(light)
    lights.append((light, offset))

for index, shot in enumerate(params.get("shots") or []):
    lens = float(shot.get("lens") or 85)
    distance_factor = float(shot.get("distance_factor") or 2.2)
    target_height = float(shot.get("target_height") or 0.6)
    angle_deg = float(shot.get("angle_deg") or 0)

    cam_data.lens = lens
    target = Vector((center_x, center_y, min_v.z + height * target_height))
    distance = height * distance_factor
    rad = __import__("math").radians(angle_deg)
    cam.location = (
        target.x + distance * __import__("math").sin(rad),
        target.y - distance * __import__("math").cos(rad),
        target.z,
    )
    cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()

    for light, offset in lights:
        light.location = (target.x + offset[0], target.y + offset[1], target.z + offset[2])
        light.rotation_euler = (target - light.location).to_track_quat("-Z", "Y").to_euler()

    out_name = shot.get("out") or f"shot_{index:03d}.png"
    out_path = params["out_dir"].rstrip("\\\\/") + "/" + out_name
    scene.render.filepath = out_path
    frame_started = time.time()
    bpy.ops.render.render(write_still=True)
    seconds = round(time.time() - frame_started, 3)
    if first_seconds is None:
        first_seconds = seconds
    renders.append({"file": out_path, "seconds": seconds})

result = {
    "import_seconds": import_seconds,
    "first_render_seconds": first_seconds,
    "renders": renders,
}
print("RESULT_JSON " + json.dumps(result, ensure_ascii=False))
'''
