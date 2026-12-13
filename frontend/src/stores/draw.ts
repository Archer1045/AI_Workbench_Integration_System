// AI 绘画状态：多组提示词批量生成
import { message, Modal } from 'antd';
import useStore from 'resso';
import {
  api,
  type BatchJob,
  type DrawGroupInput,
  type DrawResult,
  type PromptBodyProfile,
  type PromptBodyBuild,
  type PromptDocumentMode,
  type PromptHeightFrame,
  type PromptDocumentResolveResult,
  type PromptDocumentV1,
  type PromptValidation,
} from '../api';
import { batchElapsedSeconds } from '../drawTiming';
import { getRuntimeConfig } from './runtimeConfig';
import { uiStore } from './ui';
import {
  createBodyProfile,
  createEmptyStructuredDocument,
  createLegacyDocument,
  createStructuredDocumentFromLegacy,
  isBodyProfileEmpty,
  isPromptDocumentEmpty,
  normalizeBodyProfile,
  normalizePromptDocument,
} from '../promptDocument';

export type SharedBlockPosition = 'prefix' | 'suffix';

/** 共享块类型：tags 是普通标签块，role 是角色块（写入后参与分区）。 */
export type SharedBlockKind = 'tags' | 'role';

/** 角色槽位：female / male / other；other 不写单人性别标签。 */
export type RoleSlot = 'female' | 'male' | 'other';

/** 角色分区：后端 _normalize_character_regions 要求坐标归一化到 0-1。 */
export interface CharacterRegion {
  prompt: string;
  x: number;
  y: number;
  w: number;
  h: number;
  strength: number;
}

/** 一组的装配结果：全局 prompt 与可选的角色分区。 */
export interface GroupComposition {
  prompt: string;
  character_regions?: CharacterRegion[];
  /** 有角色块时为 true，后端走「先出底图、再逐个重绘角色」的两段式流程。 */
  role_mode?: boolean;
  /** 分档（渔渔 12.1）：plain=纯文本保统一构图、area=双人硬分区、role=两阶段精修。 */
  mode_kind?: 'plain' | 'area' | 'role';
}

export interface SharedTagBlock {
  id: string;
  name: string;
  tags: string;
  position: SharedBlockPosition;
  kind?: SharedBlockKind;
  roleSlot?: RoleSlot;
  outfit?: string;
}

export interface DrawGroup {
  id: string;
  prompt: string;
  prompt_document: PromptDocumentV1 | null;
  mode: PromptDocumentMode;
  body_profile: PromptBodyProfile;
  count: number;
  enabled?: boolean;
  sharedBlockIds?: string[];
}

export interface DrawPersistState {
  model: string;
  groups: DrawGroup[];
  sharedBlocks: SharedTagBlock[];
  negativePrompt: string;
  width: number;
  height: number;
  steps: number | null;
  cfg: number;
  loras: string[];
  loraStrengthModel: number;
  loraStrengthClip: number;
  loraStrengths: Record<string, { model: number; clip: number }>;
}

export const DRAW_STATE_KEY = 'rider-studio:draw-state-v2';
export const LEGACY_DRAW_STATE_KEY = 'rider-studio:draw-state-v1';
const DRAW_TASK_KEY = 'rider-studio:draw-task-v1';
const DRAW_LAST_KEY = 'rider-studio:draw-last-v1';
const DRAW_STATE_VERSION = 2;
function drawConfig() {
  return getRuntimeConfig().draw;
}

export const MAX_GROUP_COUNT = drawConfig().max_group_count;
export const MAX_TOTAL_COUNT = drawConfig().max_total_count;

interface DrawState {
  model: string;
  groups: DrawGroup[];
  sharedBlocks: SharedTagBlock[];
  negativePrompt: string;
  width: number;
  height: number;
  steps: number | null;
  cfg: number;
  loras: string[];
  loraStrengthModel: number;
  loraStrengthClip: number;
  loraStrengths: Record<string, { model: number; clip: number }>;
  lorasVersion: number;
  generating: boolean;
  submitting: boolean;
  status: string;
  batchId: string;
  total: number;
  done: number;
  elapsedSeconds: number;
  elapsedSyncedAt: number;
  results: DrawResult[];
  restoreVersion: number;
  [key: string]: unknown;
}

interface DrawLastSnapshot {
  v: 1;
  kind: 'batch' | 'preview';
  batchId?: string;
  result?: DrawResult;
}

const defaultPrompt = drawConfig().default_prompt;

function clampNumber(value: unknown, min: number, max: number, fallback: number): number {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(max, Math.max(min, num));
}

function parseLorasJson(value: string): string[] {
  const text = value.trim();
  if (!text || text === '[]') return [];
  try {
    const parsed = JSON.parse(text);
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : [];
  } catch {
    return text
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean);
  }
}

function promptTags(value: string): string[] {
  return value
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

function withGlobalNegative(
  document: PromptDocumentV1,
  negativePrompt: string,
): PromptDocumentV1 {
  const next = normalizePromptDocument(document);
  const existing = new Set(next.negative.custom.tags.map((tag) => tag.toLowerCase()));
  for (const tag of promptTags(negativePrompt)) {
    if (!existing.has(tag.toLowerCase())) {
      next.negative.custom.tags.push(tag);
      existing.add(tag.toLowerCase());
    }
  }
  return next;
}

function documentForGroupRequest(
  group: DrawGroup,
  negativePrompt: string,
): PromptDocumentV1 | null {
  if (group.mode === 'structured') {
    return withGlobalNegative(
      group.prompt_document || createEmptyStructuredDocument(),
      negativePrompt,
    );
  }
  if (isBodyProfileEmpty(group.body_profile)) return null;
  return withGlobalNegative(
    createStructuredDocumentFromLegacy(group.prompt, negativePrompt, group.body_profile),
    negativePrompt,
  );
}

export function loadDrawState(): DrawPersistState | null {
  try {
    const config = drawConfig();
    let raw = localStorage.getItem(DRAW_STATE_KEY);
    let sourceVersion = DRAW_STATE_VERSION;
    if (!raw) {
      raw = localStorage.getItem(LEGACY_DRAW_STATE_KEY);
      sourceVersion = 1;
    }
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<DrawPersistState> & { v?: number };
    if (!parsed || parsed.v !== sourceVersion) return null;
    const groups = Array.isArray(parsed.groups)
      ? parsed.groups.filter(
          (group): group is DrawGroup => {
            const candidate = group as Partial<DrawGroup>;
            return (
              !!candidate &&
              typeof candidate.id === 'string' &&
              typeof candidate.prompt === 'string' &&
              typeof candidate.count === 'number'
            );
          },
        )
      : [];
    if (groups.length === 0) return null;
    const rawStrengths = parsed.loraStrengths as Record<string, { model?: unknown; clip?: unknown }> | undefined;
    const loraStrengths: Record<string, { model: number; clip: number }> = {};
    if (rawStrengths) {
      for (const [name, value] of Object.entries(rawStrengths)) {
        if (value && typeof value.model === 'number' && typeof value.clip === 'number') {
          loraStrengths[name] = {
            model: clampNumber(
              value.model,
              config.lora_strength_min,
              config.lora_strength_max,
              config.default_lora_strength_model,
            ),
            clip: clampNumber(
              value.clip,
              config.lora_strength_min,
              config.lora_strength_max,
              config.default_lora_strength_clip,
            ),
          };
        }
      }
    }
    const sharedBlocks = Array.isArray(parsed.sharedBlocks)
      ? parsed.sharedBlocks.filter((block): block is SharedTagBlock => {
          const candidate = block as Partial<SharedTagBlock>;
          return (
            !!candidate &&
            typeof candidate.id === 'string' &&
            typeof candidate.name === 'string' &&
            typeof candidate.tags === 'string' &&
            (candidate.position === 'prefix' || candidate.position === 'suffix')
          );
        })
      : [];
    return {
      model: typeof parsed.model === 'string' && parsed.model ? parsed.model : config.default_model,
      sharedBlocks,
      groups: groups.map((group) => {
        const mode: PromptDocumentMode = sourceVersion === 1 ? 'legacy' : group.mode === 'structured' ? 'structured' : 'legacy';
        const document =
          sourceVersion === 1
            ? createLegacyDocument(group.prompt, typeof parsed.negativePrompt === 'string' ? parsed.negativePrompt : '')
            : group.prompt_document
              ? normalizePromptDocument(group.prompt_document)
              : mode === 'structured'
                ? createEmptyStructuredDocument()
                : createLegacyDocument(group.prompt);
        return {
          ...group,
          mode,
          body_profile: normalizeBodyProfile(group.body_profile),
          prompt_document: document,
          count: clampNumber(
            group.count,
            config.group_count_min,
            config.max_group_count,
            config.group_count_min,
          ),
        };
      }),
      negativePrompt:
        typeof parsed.negativePrompt === 'string'
          ? parsed.negativePrompt
          : config.default_negative_prompt,
      width: clampNumber(parsed.width, config.width_min, config.width_max, config.default_width),
      height: clampNumber(parsed.height, config.height_min, config.height_max, config.default_height),
      steps:
        parsed.steps == null
          ? null
          : clampNumber(parsed.steps, config.steps_min, config.steps_max, config.default_steps),
      cfg: clampNumber(parsed.cfg, config.cfg_min, config.cfg_max, config.default_cfg),
      loras: Array.isArray(parsed.loras) ? parsed.loras.filter((item): item is string => typeof item === 'string') : [],
      loraStrengthModel: clampNumber(
        parsed.loraStrengthModel,
        config.lora_strength_min,
        config.lora_strength_max,
        config.default_lora_strength_model,
      ),
      loraStrengthClip: clampNumber(
        parsed.loraStrengthClip,
        config.lora_strength_min,
        config.lora_strength_max,
        config.default_lora_strength_clip,
      ),
      loraStrengths,
    };
  } catch {
    return null;
  }
}

export function saveDrawState(state: DrawPersistState): void {
  try {
    localStorage.setItem(DRAW_STATE_KEY, JSON.stringify({ v: DRAW_STATE_VERSION, ...state }));
  } catch {
    // 隐私模式或存储满时静默失败
  }
}

function saveDrawTask(batchId: string): void {
  try {
    localStorage.setItem(DRAW_TASK_KEY, JSON.stringify({ batchId }));
  } catch {
    // 忽略存储失败
  }
}

function clearDrawTask(): void {
  try {
    localStorage.removeItem(DRAW_TASK_KEY);
  } catch {
    // 忽略存储失败
  }
}

function loadDrawTask(): string {
  try {
    const raw = localStorage.getItem(DRAW_TASK_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as { batchId?: string };
      if (parsed?.batchId) return parsed.batchId;
    }
  } catch {
    // 忽略解析失败
  }
  return '';
}

function saveDrawLast(snapshot: DrawLastSnapshot): void {
  try {
    localStorage.setItem(DRAW_LAST_KEY, JSON.stringify(snapshot));
  } catch {
    // 忽略存储失败
  }
}

function loadDrawLast(): DrawLastSnapshot | null {
  try {
    const raw = localStorage.getItem(DRAW_LAST_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<DrawLastSnapshot>;
    if (parsed?.v !== 1) return null;
    if (parsed.kind === 'batch' && typeof parsed.batchId === 'string' && parsed.batchId) {
      return { v: 1, kind: 'batch', batchId: parsed.batchId };
    }
    if (parsed.kind === 'preview' && parsed.result?.image_url) {
      return { v: 1, kind: 'preview', result: parsed.result };
    }
    return null;
  } catch {
    return null;
  }
}

function clearDrawLast(): void {
  try {
    localStorage.removeItem(DRAW_LAST_KEY);
  } catch {
    // 忽略存储失败
  }
}

const saved = loadDrawState();
const drawDefaults = drawConfig();

export const drawStore = useStore<DrawState>({
  model: saved?.model ?? drawDefaults.default_model,
  groups: saved?.groups ?? [createDrawGroup(defaultPrompt, 'group-1', 'legacy')],
  sharedBlocks: saved?.sharedBlocks ?? [],
  negativePrompt: saved?.negativePrompt ?? drawDefaults.default_negative_prompt,
  width: saved?.width ?? drawDefaults.default_width,
  height: saved?.height ?? drawDefaults.default_height,
  steps: saved ? saved.steps ?? null : drawDefaults.default_steps,
  cfg: saved?.cfg ?? drawDefaults.default_cfg,
  loras: saved?.loras ?? [],
  loraStrengthModel: saved?.loraStrengthModel ?? drawDefaults.default_lora_strength_model,
  loraStrengthClip: saved?.loraStrengthClip ?? drawDefaults.default_lora_strength_clip,
  loraStrengths: saved?.loraStrengths ?? {},
  lorasVersion: 0,
  generating: false,
  submitting: false,
  status: '',
  batchId: '',
  total: 0,
  done: 0,
  elapsedSeconds: 0,
  elapsedSyncedAt: 0,
  results: [],
  restoreVersion: 0,
});

function nextGroupId(): string {
  return `group-${Date.now()}-${Math.floor(Math.random() * 1000)}`;
}

export function createDrawGroup(
  prompt = '',
  id = nextGroupId(),
  mode: PromptDocumentMode = 'structured',
): DrawGroup {
  return {
    id,
    prompt,
    mode,
    body_profile: createBodyProfile(),
    prompt_document:
      mode === 'legacy' ? createLegacyDocument(prompt) : createEmptyStructuredDocument(),
    count: drawConfig().group_count_min,
    enabled: true,
    sharedBlockIds: [],
  };
}

export function createNewPromptGroup(): DrawGroup {
  return createDrawGroup('', nextGroupId(), 'legacy');
}

export function addGroup(): DrawGroup {
  const group = createNewPromptGroup();
  drawStore.groups = [...drawStore.groups, group];
  return group;
}

export function removeGroup(id: string): void {
  if (drawStore.groups.length <= 1) return;
  drawStore.groups = drawStore.groups.filter((group) => group.id !== id);
}

export function moveGroupTo(sourceId: string, targetId: string): void {
  if (sourceId === targetId) return;
  const next = [...drawStore.groups];
  const sourceIndex = next.findIndex((group) => group.id === sourceId);
  const targetIndex = next.findIndex((group) => group.id === targetId);
  if (sourceIndex < 0 || targetIndex < 0) return;
  const [moved] = next.splice(sourceIndex, 1);
  next.splice(targetIndex, 0, moved);
  drawStore.groups = next;
}

export function duplicateGroup(id: string): DrawGroup | null {
  const source = drawStore.groups.find((group) => group.id === id);
  if (!source) return null;
  const copy: DrawGroup = {
    ...source,
    id: nextGroupId(),
    prompt_document: source.prompt_document
      ? normalizePromptDocument(source.prompt_document)
      : null,
  };
  const index = drawStore.groups.findIndex((group) => group.id === id);
  const next = [...drawStore.groups];
  next.splice(index + 1, 0, copy);
  drawStore.groups = next;
  return copy;
}

export function updateGroupPrompt(id: string, prompt: string): void {
  drawStore.groups = drawStore.groups.map((group) => {
    if (group.id !== id) return group;
    if (group.mode === 'legacy') {
      return {
        ...group,
        prompt,
        prompt_document: createLegacyDocument(prompt, drawStore.negativePrompt),
      };
    }
    return {
      ...group,
      prompt,
      prompt_document: normalizePromptDocument({
        ...(group.prompt_document || createEmptyStructuredDocument()),
        custom: {
          ...(group.prompt_document?.custom || { global_tags: [], user_notes: '' }),
          global_tags: promptTags(prompt),
        },
      }),
    };
  });
}

export function updateLegacyBodyProfile(
  id: string,
  field: keyof PromptBodyProfile,
  value: PromptHeightFrame | PromptBodyBuild,
): void {
  drawStore.groups = drawStore.groups.map((group) =>
    group.id === id && group.mode === 'legacy'
      ? {
          ...group,
          body_profile: createBodyProfile({
            ...group.body_profile,
            [field]: value,
          }),
        }
      : group,
  );
}

export function updateGroupDocument(id: string, document: PromptDocumentV1): void {
  const normalized = normalizePromptDocument(document);
  drawStore.groups = drawStore.groups.map((group) =>
    group.id === id ? { ...group, prompt_document: normalized, mode: normalized.mode } : group,
  );
}

export function setGroupMode(id: string, mode: PromptDocumentMode): void {
  drawStore.groups = drawStore.groups.map((group) => {
    if (group.id !== id || group.mode === mode) return group;
    if (mode === 'legacy') {
      const firstCharacter =
        group.prompt_document?.characters.find((character) => character.enabled !== false) ||
        group.prompt_document?.characters[0];
      return {
        ...group,
        mode,
        body_profile: normalizeBodyProfile(firstCharacter || group.body_profile),
        prompt_document: createLegacyDocument(group.prompt, drawStore.negativePrompt),
      };
    }
    const document = createStructuredDocumentFromLegacy(
      group.prompt,
      drawStore.negativePrompt,
      group.body_profile,
    );
    return { ...group, mode, prompt_document: document };
  });
}

export function groupHasPrompt(group: DrawGroup): boolean {
  return group.mode === 'legacy'
    ? Boolean(group.prompt.trim())
    : !isPromptDocumentEmpty(group.prompt_document);
}

function splitTagList(value: string): string[] {
  return value
    .split(',')
    .map((tag) => tag.trim())
    .filter(Boolean);
}

function dedupeTags(tags: string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const tag of tags) {
    const key = tag.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(tag);
  }
  return result;
}

export function groupHasSharedBlocks(group: DrawGroup): boolean {
  return (group.sharedBlockIds?.length ?? 0) > 0;
}

export function composeGroupPrompt(group: DrawGroup, blocks: SharedTagBlock[]): string {
  if (!group.sharedBlockIds?.length) return group.prompt.trim();
  const referenced = group.sharedBlockIds
    .map((id) => blocks.find((block) => block.id === id))
    .filter((block): block is SharedTagBlock => !!block);
  const prefixTags = referenced
    .filter((block) => block.position === 'prefix')
    .flatMap((block) => splitTagList(block.tags));
  const suffixTags = referenced
    .filter((block) => block.position === 'suffix')
    .flatMap((block) => splitTagList(block.tags));
  const merged = [...prefixTags, ...splitTagList(group.prompt), ...suffixTags];
  return dedupeTags(merged).join(', ');
}

/** 角色块：老数据没有 kind，按普通标签块处理，保证行为不变。 */
export function isRoleBlock(block: SharedTagBlock): boolean {
  return (
    block.kind === 'role' &&
    (block.roleSlot === 'female' || block.roleSlot === 'male' || block.roleSlot === 'other')
  );
}

const ROLE_SLOT_ANCHOR: Record<RoleSlot, string> = {
  female: '1girl',
  male: '1boy',
  other: '',
};

/**
 * 汇总角色槽位生成全局人数声明，只生成一次。
 * 两个 female 必须写 2girls 而不是两份 1girl：后端 _expected_count 对性别标签取集合归一，
 * 两份 1girl 仍算 1 人。other 用裸数量短语，避免 1other 这种后端识别不了的标签。
 */
export function roleCountDeclaration(slots: RoleSlot[]): string {
  const total = slots.length;
  if (total === 0) return '';
  if (slots.includes('other')) {
    const words: Record<number, string> = { 2: 'two', 3: 'three', 4: 'four' };
    return `${words[total] || total} characters`;
  }
  const female = slots.filter((slot) => slot === 'female').length;
  const male = slots.filter((slot) => slot === 'male').length;
  const parts: string[] = [];
  if (female >= 2) parts.push(`${female}girls`);
  else if (female === 1) parts.push('1girl');
  if (male >= 2) parts.push(`${male}boys`);
  else if (male === 1) parts.push('1boy');
  return parts.join(', ');
}

/** 角色段：性别锚点 + 身份/外观标签 + 服装，段内去重。 */
function roleBlockTags(block: SharedTagBlock): string[] {
  const anchor = block.roleSlot ? ROLE_SLOT_ANCHOR[block.roleSlot] : '';
  return dedupeTags([
    ...(anchor ? [anchor] : []),
    ...splitTagList(block.tags),
    ...splitTagList(block.outfit || ''),
  ]);
}

/**
 * 横向布局：双人左右、三人三等分；单人不生成分区。
 * 相邻分区各让出一小段宽度做重叠，让交界处两套条件混合，避免画面像两张图硬拼；
 * 上下留白，避免角色条件贴满整条画面高度、把背景也一起固定死。
 */
export function buildCharacterRegions(regionPrompts: string[]): CharacterRegion[] {
  if (regionPrompts.length < 2) return [];
  const count = regionPrompts.length;
  const width = 1 / count;
  // 实测这组比例（双人：各 60% 宽、左 0 / 右 40%）配合 base 0.6 能同时保住身份与互动。
  const marginY = 0.06;
  return regionPrompts.map((prompt, index) => {
    const left = Math.max(0, index * width * 0.8);
    const right = Math.min(1, (index + 1) * width * 1.2);
    return {
      prompt,
      x: left,
      y: marginY,
      w: right - left,
      h: 1 - marginY * 2,
      strength: 0.9,
    };
  });
}

/** 互动词：命中时优先纯文本，保持全图统一构图（渔渔 12.1）。 */
const INTERACTION_WORDS = [
  'hug',
  'hugging',
  'kiss',
  'kissing',
  'embrace',
  'embracing',
  'cuddle',
  'cuddling',
  'holding hands',
  'hand-holding',
  'hand holding',
  'on lap',
  'lap sitting',
  'piggyback',
  'touching',
  'caress',
  'caressing',
  'snuggle',
  'snuggling',
  '拥抱',
  '相拥',
  '接吻',
  '亲吻',
  '牵手',
  '抱着',
  '依偎',
  '贴身',
];

function hasInteractionCue(text: string): boolean {
  const lower = text.toLowerCase();
  return INTERACTION_WORDS.some((word) => lower.includes(word));
}

/**
 * 装配一组提示词。
 * 没有角色块时与旧行为逐字一致；有角色块时按渔渔 12.1 分三档：
 * 命中互动词 → 纯文本（角色外观并入全局，保统一构图）；
 * 三人及以上 → 两阶段精修（role_mode）；
 * 双人并排/接触少 → 硬 area 高级选项。
 */
export function composeGroupPayload(
  group: DrawGroup,
  blocks: SharedTagBlock[],
): GroupComposition {
  const referenced = (group.sharedBlockIds || [])
    .map((id) => blocks.find((block) => block.id === id))
    .filter((block): block is SharedTagBlock => !!block);
  const roleBlocks = referenced.filter(isRoleBlock);
  if (!roleBlocks.length) {
    return { prompt: composeGroupPrompt(group, blocks) };
  }
  const plainBlocks = referenced.filter((block) => !isRoleBlock(block));
  const prefixTags = plainBlocks
    .filter((block) => block.position === 'prefix')
    .flatMap((block) => splitTagList(block.tags));
  const suffixTags = plainBlocks
    .filter((block) => block.position === 'suffix')
    .flatMap((block) => splitTagList(block.tags));
  const declaration = roleCountDeclaration(roleBlocks.map((block) => block.roleSlot as RoleSlot));
  const regionPrompts = roleBlocks.map((block) => roleBlockTags(block).join(', '));
  const roleTags = roleBlocks.flatMap((block) => roleBlockTags(block));
  const globalSegments = dedupeTags([
    ...(declaration ? [declaration] : []),
    ...prefixTags,
    ...splitTagList(group.prompt),
    ...suffixTags,
  ]);
  // 互动语义是跨角色的：一旦出现拥抱/接吻等词，分区会把每个人各画各的，
  // 所以优先纯文本，让模型自己安排构图（record 27939 的对比结论）。
  if (hasInteractionCue([...globalSegments, ...roleTags].join(', '))) {
    const prompt = dedupeTags([...globalSegments, ...roleTags]).join(', ');
    return { prompt, mode_kind: 'plain' };
  }
  // 三人及以上：每个分区只剩三分之一宽，硬 area 会互抢，走两阶段精修。
  if (roleBlocks.length >= 3) {
    const prompt = dedupeTags([
      ...globalSegments,
      `${roleBlocks.length} characters in the same scene`,
      'interacting with each other',
    ]).join(', ');
    return {
      prompt,
      character_regions: buildCharacterRegions(regionPrompts),
      role_mode: true,
      mode_kind: 'role',
    };
  }
  // 双人并排、接触少：硬 area 可作为高级选项，但不进两阶段。
  const prompt = dedupeTags([...globalSegments, '2 characters in the same scene']).join(', ');
  return { prompt, character_regions: buildCharacterRegions(regionPrompts), mode_kind: 'area' };
}

export function updateGroupCount(id: string, count: number): void {
  const config = drawConfig();
  const clamped = Math.min(
    Math.max(config.group_count_min, Math.round(count || config.group_count_min)),
    config.max_group_count,
  );
  const totalAfter = drawStore.groups.reduce((sum, group) => {
    // 停用的组不会提交，也不应占用总张数额度
    if (group.enabled === false) return sum;
    const nextCount =
      group.id === id
        ? clamped
        : Math.min(Math.max(config.group_count_min, group.count), config.max_group_count);
    return sum + nextCount;
  }, 0);
  if (totalAfter > config.max_total_count) {
    message.warning(`总张数最多 ${config.max_total_count} 张，请先减少其他组张数`);
    return;
  }
  drawStore.groups = drawStore.groups.map((group) => (group.id === id ? { ...group, count: clamped } : group));
}

function nextSharedBlockId(): string {
  return `block-${Date.now()}-${Math.floor(Math.random() * 1000)}`;
}

export function addSharedBlock(): SharedTagBlock {
  const block: SharedTagBlock = {
    id: nextSharedBlockId(),
    name: `共享块 ${drawStore.sharedBlocks.length + 1}`,
    tags: '',
    position: 'prefix',
    kind: 'tags',
  };
  drawStore.sharedBlocks = [...drawStore.sharedBlocks, block];
  return block;
}

export function updateSharedBlock(
  id: string,
  patch: Partial<Omit<SharedTagBlock, 'id'>>,
): void {
  drawStore.sharedBlocks = drawStore.sharedBlocks.map((block) =>
    block.id === id ? { ...block, ...patch } : block,
  );
}

export function removeSharedBlock(id: string): void {
  drawStore.sharedBlocks = drawStore.sharedBlocks.filter((block) => block.id !== id);
  drawStore.groups = drawStore.groups.map((group) => ({
    ...group,
    sharedBlockIds: (group.sharedBlockIds || []).filter((blockId) => blockId !== id),
  }));
}

export function setGroupSharedBlocks(groupId: string, blockIds: string[]): void {
  drawStore.groups = drawStore.groups.map((group) =>
    group.id === groupId ? { ...group, sharedBlockIds: blockIds } : group,
  );
}

export function updateGroupEnabled(id: string, enabled: boolean): void {
  drawStore.groups = drawStore.groups.map((group) =>
    group.id === id ? { ...group, enabled } : group,
  );
}

/** 批量设置提示词组的启用状态，一次替换整个数组，避免逐组触发多次更新。 */
export function setGroupsEnabled(ids: string[], enabled: boolean): void {
  const targetIds = new Set(ids);
  drawStore.groups = drawStore.groups.map((group) =>
    targetIds.has(group.id) ? { ...group, enabled } : group,
  );
}

async function validatePrompts(): Promise<boolean> {
  const issues: string[] = [];
  let hardBlocked = false;
  for (const group of drawStore.groups) {
    if (group.enabled === false) continue;
    // legacy 组的真实提示词要过装配器，只引用角色块、组内提示词为空时也算有内容。
    const composition = group.mode === 'legacy' ? composeGroupPayload(group, drawStore.sharedBlocks) : null;
    if (group.mode === 'legacy' ? !composition?.prompt : !groupHasPrompt(group)) continue;
    try {
      const document = documentForGroupRequest(group, drawStore.negativePrompt);
      if (document) {
        const { data } = await api.post<PromptDocumentResolveResult>(
          '/prompt-agent/resolve-prompt-document',
          { document },
        );
        for (const issue of [...data.errors, ...data.warnings]) issues.push(issue);
        if (data.blocked) hardBlocked = true;
        if (group.mode === 'structured' && data.prompt) {
          drawStore.groups = drawStore.groups.map((item) =>
            item.id === group.id ? { ...item, prompt: data.prompt } : item,
          );
        }
        continue;
      }
      const prompt = composition?.prompt || group.prompt.trim();
      const { data } = await api.post<PromptValidation>('/prompt/validate', {
        prompt,
        negative_prompt: drawStore.negativePrompt,
      });
      for (const issue of [...data.errors, ...data.warnings]) issues.push(issue.message);
    } catch {
      // 校验接口失败不阻止生成
    }
  }
  if (issues.length > 0) {
    Modal.warning({
      title: hardBlocked ? '内容限制阻止生成' : '提示词校验提醒',
      content: issues.map((item, index) => `${index + 1}. ${item}`).join('\n'),
    });
  }
  return !hardBlocked;
}

async function pollBatch(batchId: string): Promise<void> {
  drawStore.batchId = batchId;
  let saveErrorWarned = false;
  while (true) {
    const jobRes = await api.get<BatchJob>(`/draw/batch/${batchId}`);
    const job = jobRes.data;
    drawStore.total = job.total;
    drawStore.done = job.done;
    drawStore.elapsedSeconds = batchElapsedSeconds(job);
    drawStore.elapsedSyncedAt = Date.now();
    drawStore.results = job.results || [];
    if (!saveErrorWarned) {
      const failedItem = drawStore.results.find((item) => item.save_error);
      if (failedItem) {
        saveErrorWarned = true;
        message.warning(
          `有图片保存失败，已重试 2 次仍回退到 ComfyUI 临时地址：${failedItem.save_error}`,
        );
      }
    }
    drawStore.status =
      job.status === 'running'
        ? `正在生成 ${job.done}/${job.total} 张`
        : job.status === 'done'
          ? '生成完成'
          : job.status === 'stopped'
            ? '已停止'
            : job.status === 'interrupted'
              ? '上次任务被中断'
              : `生成失败：${job.error || ''}`;
    if (job.status === 'done' || job.status === 'error' || job.status === 'stopped' || job.status === 'interrupted') break;
    await new Promise((resolve) => setTimeout(resolve, 1500));
  }
  saveDrawLast({ v: 1, kind: 'batch', batchId });
}

async function findActiveDrawBatch(): Promise<string> {
  try {
    const { data } = await api.get<{
      busy: boolean;
      tasks?: Array<{ type: string; job_id?: string }>;
    }>('/system/busy');
    return data.tasks?.find((task) => task.type === 'draw' && task.job_id)?.job_id || '';
  } catch {
    return '';
  }
}

// 角色模式串行生成的取消标记：runRoleGroups 读取，stopDraw 置位
let activeRoleRequestId = '';
let roleDrawStopped = false;

// 角色模式：逐组逐张调单图接口，后端先出完整底图，再按角色逐个局部重绘。
async function runRoleGroups(groups: DrawGroupInput[]): Promise<void> {
  const total = groups.reduce((sum, group) => sum + group.count, 0);
  const requestId = `role-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  activeRoleRequestId = requestId;
  roleDrawStopped = false;
  drawStore.generating = true;
  drawStore.submitting = true;
  drawStore.status = '角色模式：先出底图，再逐个角色重绘...';
  drawStore.results = [];
  drawStore.batchId = '';
  drawStore.done = 0;
  drawStore.total = total;
  clearDrawLast();
  let done = 0;
  let saveErrorWarned = false;
  try {
    for (const group of groups) {
      for (let index = 0; index < group.count; index += 1) {
        if (roleDrawStopped) return;
        drawStore.status = `角色模式：第 ${done + 1}/${total} 张，底图生成中...`;
        drawStore.submitting = false;
        const { data } = await api.post<DrawResult>('/draw', {
          model: drawStore.model,
          negative_prompt: drawStore.negativePrompt,
          width: drawStore.width,
          height: drawStore.height,
          steps: drawStore.steps,
          cfg: drawStore.cfg,
          loras: drawStore.loras,
          lora_strength_model: drawStore.loraStrengthModel,
          lora_strength_clip: drawStore.loraStrengthClip,
          lora_strengths: drawStore.loraStrengths,
          prompt: group.prompt,
          prompt_document: group.prompt_document,
          character_regions: group.character_regions,
          role_mode: group.role_mode,
          request_id: requestId,
        });
        // 请求返回时已被新任务接管，丢弃这次结果
        if (activeRoleRequestId !== requestId) return;
        if (data.save_error && !saveErrorWarned) {
          saveErrorWarned = true;
          message.warning(
            `有图片保存失败，已重试 2 次仍回退到 ComfyUI 临时地址：${data.save_error}`,
          );
        }
        done += 1;
        drawStore.done = done;
        drawStore.results = [data, ...drawStore.results];
        drawStore.status = `角色模式 ${done}/${total} 完成`;
      }
    }
  } catch (e) {
    if (activeRoleRequestId !== requestId) return;
    if (roleDrawStopped) {
      drawStore.status = `已停止（完成 ${done}/${total} 张）`;
    } else {
      drawStore.status = `生成失败：${(e as Error).message}`;
    }
  } finally {
    // 只有当前任务还归自己管控时才收尾，避免覆盖用户刚发起的新任务状态
    if (activeRoleRequestId === requestId) {
      drawStore.generating = false;
      drawStore.submitting = false;
      activeRoleRequestId = '';
    }
  }
}

// 提交批量绘画任务并轮询进度；进入后立即锁住生成态，避免校验慢时被重复点击。
export async function runDraw(): Promise<void> {
  if (drawStore.generating) return;
  drawStore.generating = true;
  drawStore.submitting = true;
  drawStore.status = '正在提交...';
  const config = drawConfig();
  if (
    drawStore.steps == null ||
    Number.isNaN(drawStore.steps) ||
    drawStore.steps < config.steps_min ||
    drawStore.steps > config.steps_max
  ) {
    drawStore.generating = false;
    drawStore.submitting = false;
    message.warning(`请填写步数（${config.steps_min}-${config.steps_max}）`);
    return;
  }
  const proposedTotal = drawStore.groups.reduce(
    (sum, group) => sum + (group.enabled === false ? 0 : group.count),
    0,
  );
  if (proposedTotal > config.max_total_count) {
    drawStore.generating = false;
    drawStore.submitting = false;
    message.warning(`总张数最多 ${config.max_total_count} 张，请先减少各组张数`);
    return;
  }
  if (!(await validatePrompts())) {
    drawStore.generating = false;
    drawStore.submitting = false;
    return;
  }
  const groups: DrawGroupInput[] = drawStore.groups
    .filter((group) => {
      if (group.enabled === false) return false;
      if (group.mode === 'structured') return groupHasPrompt(group);
      return groupHasPrompt(group) || groupHasSharedBlocks(group);
    })
    .map((group) => {
      // 角色块在装配器里拆成「全局人数声明+场景」与「角色分区」，其余情况与旧行为一致。
      const composition = group.mode === 'legacy' ? composeGroupPayload(group, drawStore.sharedBlocks) : null;
      return {
        prompt: composition ? composition.prompt : group.prompt.trim(),
        // 有角色分区时不能同时提交结构化文档：后端会用文档重新拼 prompt，分区信息对不上。
        prompt_document:
          composition?.mode_kind === 'plain' || composition?.character_regions?.length
            ? null
            : documentForGroupRequest(group, drawStore.negativePrompt),
        character_regions: composition?.character_regions,
        role_mode: composition?.role_mode,
        count: Math.min(
          Math.max(config.group_count_min, group.count),
          config.max_group_count,
        ),
      };
    });
  if (groups.length === 0) {
    drawStore.generating = false;
    drawStore.submitting = false;
    drawStore.status = '请至少填写一组提示词';
    return;
  }
  if (groups.some((group) => group.role_mode)) {
    // 角色模式由 runRoleGroups 自己管理生成态，先复位避免被它的入口守卫拦下
    drawStore.generating = false;
    drawStore.submitting = false;
    await runRoleGroups(groups);
    return;
  }
  drawStore.status = '正在提交任务...';
  drawStore.results = [];
  drawStore.batchId = '';
  drawStore.done = 0;
  drawStore.elapsedSeconds = 0;
  drawStore.elapsedSyncedAt = Date.now();
  drawStore.total = groups.reduce((sum, group) => sum + group.count, 0);
  clearDrawLast();
  try {
    const { data } = await api.post<{ batch_id: string; total: number; status: string }>('/draw/batch', {
      model: drawStore.model,
      negative_prompt: drawStore.negativePrompt,
      width: drawStore.width,
      height: drawStore.height,
      steps: drawStore.steps,
      cfg: drawStore.cfg,
      loras: drawStore.loras,
      lora_strength_model: drawStore.loraStrengthModel,
      lora_strength_clip: drawStore.loraStrengthClip,
      lora_strengths: drawStore.loraStrengths,
      groups,
    });
    drawStore.submitting = false;
    drawStore.batchId = data.batch_id;
    drawStore.total = data.total;
    saveDrawTask(data.batch_id);
    await pollBatch(data.batch_id);
  } catch (e) {
    drawStore.status = `生成失败：${(e as Error).message}`;
  } finally {
    drawStore.generating = false;
    drawStore.submitting = false;
    clearDrawTask();
  }
}

// 用相同或随机 seed 重新生成当前第一组提示词
export async function regenerateCurrent(seed?: number): Promise<void> {
  // 只引用角色块、组内提示词为空的 legacy 组也要能重绘。
  const group = drawStore.groups.find(
    (item) => groupHasPrompt(item) || (item.mode === 'legacy' && groupHasSharedBlocks(item)),
  );
  if (!group) {
    drawStore.status = '请至少填写一组提示词';
    return;
  }
  const config = drawConfig();
  if (
    drawStore.steps == null ||
    Number.isNaN(drawStore.steps) ||
    drawStore.steps < config.steps_min ||
    drawStore.steps > config.steps_max
  ) {
    message.warning(`请填写步数（${config.steps_min}-${config.steps_max}）`);
    return;
  }
  if (!(await validatePrompts())) return;
  const composition = group.mode === 'legacy' ? composeGroupPayload(group, drawStore.sharedBlocks) : null;
  if (composition?.role_mode) {
    await runRoleGroups([
      {
        prompt: composition.prompt,
        prompt_document: null,
        character_regions: composition.character_regions,
        role_mode: true,
        count: 1,
      },
    ]);
    return;
  }
  drawStore.generating = true;
  drawStore.status = seed ? '正在以相同 seed 重新生成...' : '正在重新生成...';
  drawStore.results = [];
  drawStore.done = 0;
  drawStore.elapsedSeconds = 0;
  drawStore.elapsedSyncedAt = Date.now();
  drawStore.total = 1;
  drawStore.batchId = '';
  clearDrawLast();
  try {
    const { data } = await api.post<{ batch_id: string; total: number; status: string }>('/draw/batch', {
      model: drawStore.model,
      negative_prompt: drawStore.negativePrompt,
      width: drawStore.width,
      height: drawStore.height,
      steps: drawStore.steps,
      cfg: drawStore.cfg,
      loras: drawStore.loras,
      lora_strength_model: drawStore.loraStrengthModel,
      lora_strength_clip: drawStore.loraStrengthClip,
      lora_strengths: drawStore.loraStrengths,
      seed: seed ?? undefined,
      groups: [
        {
          // 重绘必须走与首次生成相同的装配器，否则共享块和角色分区会被丢掉。
          prompt: composition ? composition.prompt : group.prompt.trim(),
          prompt_document:
            composition?.mode_kind === 'plain' || composition?.character_regions?.length
              ? null
              : documentForGroupRequest(group, drawStore.negativePrompt),
          character_regions: composition?.character_regions,
          role_mode: composition?.role_mode,
          count: 1,
        },
      ],
    });
    drawStore.batchId = data.batch_id;
    drawStore.total = data.total;
    saveDrawTask(data.batch_id);
    await pollBatch(data.batch_id);
  } catch (e) {
    drawStore.status = `生成失败：${(e as Error).message}`;
  } finally {
    drawStore.generating = false;
    clearDrawTask();
  }
}

export function restoreDrawRecord(record: {
  prompt?: string;
  negative_prompt?: string;
  width?: number;
  height?: number;
  steps?: number;
  cfg?: number;
  model?: string;
  image_url?: string;
  seed?: number | null;
  loras_json?: string | string[] | null;
  prompt_document_json?: string;
}): void {
  if (drawStore.groups.length === 0) {
    drawStore.groups = [createDrawGroup('', 'group-1', 'legacy')];
  }
  let document = createLegacyDocument(record.prompt || '', record.negative_prompt || '');
  if (record.prompt_document_json) {
    try {
      const parsed = JSON.parse(record.prompt_document_json) as PromptDocumentV1;
      if (parsed && typeof parsed === 'object') document = normalizePromptDocument(parsed);
    } catch {
      // 无效快照回退为旧文本文档
    }
  }
  drawStore.groups = [
    {
      ...drawStore.groups[0],
      prompt: record.prompt || document.raw_override.prompt || '',
      prompt_document: document,
      mode: document.mode,
      body_profile: normalizeBodyProfile(
        document.characters[0] || drawStore.groups[0].body_profile,
      ),
    },
  ];
  drawStore.negativePrompt = record.negative_prompt || '';
  if (record.width) drawStore.width = record.width;
  if (record.height) drawStore.height = record.height;
  if (record.steps) drawStore.steps = record.steps;
  if (record.cfg) drawStore.cfg = record.cfg;
  if (record.model) drawStore.model = record.model;
  if (record.loras_json != null) {
    const raw = record.loras_json;
    const parsed: string[] = Array.isArray(raw) ? raw : parseLorasJson(raw);
    if (Array.isArray(parsed)) {
      drawStore.loras = parsed.filter((name): name is string => typeof name === 'string' && Boolean(name));
    }
  }
  drawStore.results = record.image_url ? [{ image_url: record.image_url, seed: record.seed ?? undefined }] : [];
  drawStore.status = record.image_url ? '已恢复历史记录预览' : '已恢复历史记录配置';
  drawStore.restoreVersion += 1;
  if (record.image_url) {
    saveDrawLast({ v: 1, kind: 'preview', result: { image_url: record.image_url, seed: record.seed ?? undefined } });
  } else {
    clearDrawLast();
  }
  uiStore.activeTab = 'draw';
}

// 页面刷新后恢复未完成的绘画任务
export async function resumeDrawTask(): Promise<boolean> {
  const batchId = loadDrawTask() || (await findActiveDrawBatch());
  if (!batchId || drawStore.generating) return false;
  drawStore.generating = true;
  drawStore.status = '正在恢复历史任务...';
  try {
    await pollBatch(batchId);
    return true;
  } catch (e) {
    drawStore.status = `任务恢复失败：${(e as Error).message}`;
    return false;
  } finally {
    drawStore.generating = false;
    clearDrawTask();
  }
}

// 刷新后恢复上一次完成的结果（批量任务由后端 batch_jobs 回捞，历史预览用快照）
export async function restoreDrawLast(): Promise<void> {
  const snapshot = loadDrawLast();
  if (!snapshot) return;
  if (snapshot.kind === 'preview' && snapshot.result?.image_url) {
    drawStore.results = [snapshot.result];
    drawStore.status = '已恢复上次预览结果';
    return;
  }
  if (snapshot.kind !== 'batch' || !snapshot.batchId) return;
  try {
    const { data } = await api.get<BatchJob>(`/draw/batch/${snapshot.batchId}`);
    if (!data || !Array.isArray(data.results)) {
      clearDrawLast();
      return;
    }
    drawStore.total = data.total || 0;
    drawStore.done = data.done || 0;
    drawStore.elapsedSeconds = batchElapsedSeconds(data);
    drawStore.elapsedSyncedAt = Date.now();
    drawStore.results = data.results || [];
    drawStore.status = data.status === 'done' ? '已恢复上次生成结果' : `上次结果：${data.status || '未完成'}`;
    if (data.status === 'running') {
      // 运行中的任务交给 resumeDrawTask 轮询，这里只回填已完成快照
      clearDrawLast();
    }
  } catch {
    clearDrawLast();
  }
}

// 清空当前结果与上次结果快照（仅新任务开始或用户主动清空时调用）
export function clearDrawResult(): void {
  clearDrawLast();
  drawStore.results = [];
  drawStore.status = '';
  drawStore.batchId = '';
  drawStore.done = 0;
  drawStore.elapsedSeconds = 0;
  drawStore.elapsedSyncedAt = 0;
  drawStore.total = 0;
}

// 停止当前批量绘画任务
export async function stopDraw(): Promise<void> {
  if (!drawStore.generating) return;
  if (drawStore.batchId) {
    drawStore.status = '正在停止...';
    try {
      await api.post(`/draw/batch/${drawStore.batchId}/stop`);
    } catch (e) {
      drawStore.status = `停止失败：${(e as Error).message}`;
    }
    return;
  }
  if (!activeRoleRequestId) return;
  // 角色模式串行生成：先置本地标记，再通知后端中断当前这张图
  roleDrawStopped = true;
  drawStore.status = '正在停止...';
  try {
    await api.post(`/draw/cancel/${encodeURIComponent(activeRoleRequestId)}`);
    drawStore.status = '已停止';
  } catch {
    // 任务可能刚好结束，取消请求 404 属正常情况
    drawStore.status = '已停止';
  }
  drawStore.generating = false;
}
