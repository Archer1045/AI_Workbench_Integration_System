"""Blender headless 渲染脚本：读取 params.json，导入 VRM、摆姿势、逐张渲染。"""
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
    out_path = params["out_dir"].rstrip("\\/") + "/" + out_name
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
