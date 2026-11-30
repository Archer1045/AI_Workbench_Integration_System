// 提示词 Agent 状态
import { Modal } from 'antd';
import useStore from 'resso';
import { api, type PromptAgentResult, type PromptCaptionDetails } from '../api';
import { createLegacyDocument, isPromptDocumentEmpty } from '../promptDocument';
import { createDrawGroup, drawStore, runDraw } from './draw';
import { buildStructuredDocumentFromSlotTags, hasAnySlotTag } from './promptDocumentMap';
import { uiStore } from './ui';

// 反推结果是否映射成结构化文档（开关持久化，默认开启）。
// 与 REVERSE_STATE_KEY 同理：必须在 store 创建前声明，避免 TDZ。
const REVERSED_STRUCTURED_KEY = 'rider-studio:prompt-reversed-structured-v1';

function loadReversedStructured(): boolean {
  try {
    return localStorage.getItem(REVERSED_STRUCTURED_KEY) !== '0';
  } catch {
    return true;
  }
}

export function setReversedStructuredEnabled(enabled: boolean): void {
  promptStore.reversedStructured = enabled;
  try {
    localStorage.setItem(REVERSED_STRUCTURED_KEY, enabled ? '1' : '0');
  } catch {
    // 隐私模式下静默失败
  }
}

export type PromptBusyStage = 'idle' | 'reversing' | 'refining' | 'drawing';

export interface PromptPreviewImage {
  url: string;
  savedPath?: string;
  seed?: number;
  elapsed?: number;
  recordId?: number;
}

interface PromptState {
  mode: 'image' | 'text';
  reverseMode: 'hybrid' | 'wd14' | 'vlm';
  reverseThreshold: number;
  reversedStructured: boolean;
  imageBase64: string | null;
  imageName: string;
  text: string;
  result: PromptAgentResult | null;
  status: string;
  autoDraw: boolean;
  // 对话工作台：previewPrompt 是 refine、预览与出口的唯一当前文本；
  // reversedDescription / previewDetails 只是首轮图片快照，不随 refine 自动同步。
  previewPrompt: string;
  reversedDescription: string;
  previewDetails: PromptCaptionDetails | null;
  previewImage: PromptPreviewImage | null;
  busyStage: PromptBusyStage;
  [key: string]: unknown;
}

// 反推模式与 WD14 阈值：与打标面板同源（0.1~0.9，默认 0.35），刷新后仍保留上次选择。
// 注意：必须在 store 创建之前声明——store 初始化会立即调用 loadReverseState()，
// 若常量声明在其后，读取会命中 TDZ 并被 catch 吞掉，导致刷新后永远退回默认档（2026-10-11 修复）。
const REVERSE_STATE_KEY = 'rider-studio:prompt-reverse-v1';

function clampThreshold(value: unknown): number {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num)) return 0.35;
  return Math.min(0.9, Math.max(0.1, num));
}

export function loadReverseState(): { reverseMode: 'hybrid' | 'wd14' | 'vlm'; reverseThreshold: number } {
  try {
    const raw = localStorage.getItem(REVERSE_STATE_KEY);
    if (!raw) return { reverseMode: 'hybrid', reverseThreshold: 0.35 };
    const parsed = JSON.parse(raw) as { mode?: string; threshold?: number };
    const mode = parsed.mode === 'wd14' || parsed.mode === 'vlm' ? parsed.mode : 'hybrid';
    return { reverseMode: mode, reverseThreshold: clampThreshold(parsed.threshold) };
  } catch {
    return { reverseMode: 'hybrid', reverseThreshold: 0.35 };
  }
}

export function setReverseOptions(mode: 'hybrid' | 'wd14' | 'vlm', threshold: number): void {
  promptStore.reverseMode = mode;
  promptStore.reverseThreshold = clampThreshold(threshold);
  try {
    localStorage.setItem(
      REVERSE_STATE_KEY,
      JSON.stringify({ mode, threshold: clampThreshold(threshold) }),
    );
  } catch {
    // 隐私模式下静默失败
  }
}

// 对话工作台草稿：只存文本与预览引用，绝不写 base64 原图与 blob URL。
const CHAT_DRAFT_KEY = 'rider-studio:prompt-chat-draft-v1';

export interface PromptChatMessage {
  role: 'user' | 'assistant';
  content: string;
  imageName?: string;
}

export interface PromptChatDraft {
  messages: PromptChatMessage[];
  previewPrompt: string;
  previewDetails: PromptCaptionDetails | null;
  previewImage: PromptPreviewImage | null;
}

const EMPTY_CHAT_DRAFT: PromptChatDraft = {
  messages: [],
  previewPrompt: '',
  previewDetails: null,
  previewImage: null,
};

export function loadChatDraft(): PromptChatDraft {
  try {
    const raw = localStorage.getItem(CHAT_DRAFT_KEY);
    if (!raw) return { ...EMPTY_CHAT_DRAFT };
    const parsed = JSON.parse(raw) as Partial<PromptChatDraft>;
    const messages = Array.isArray(parsed.messages)
      ? parsed.messages
          .filter((item) => item && (item.role === 'user' || item.role === 'assistant') && typeof item.content === 'string')
          .map((item) => ({
            role: item.role as 'user' | 'assistant',
            content: item.content,
            imageName: typeof item.imageName === 'string' ? item.imageName : undefined,
          }))
      : [];
    return {
      messages,
      previewPrompt: typeof parsed.previewPrompt === 'string' ? parsed.previewPrompt : '',
      previewDetails: (parsed.previewDetails as PromptCaptionDetails | null) ?? null,
      previewImage: (parsed.previewImage as PromptPreviewImage | null) ?? null,
    };
  } catch {
    return { ...EMPTY_CHAT_DRAFT };
  }
}

export function saveChatDraft(partial: Partial<PromptChatDraft>): void {
  try {
    localStorage.setItem(CHAT_DRAFT_KEY, JSON.stringify({ ...loadChatDraft(), ...partial }));
  } catch {
    // 隐私模式或配额满时静默失败
  }
}

export function clearChatDraft(): void {
  try {
    localStorage.removeItem(CHAT_DRAFT_KEY);
  } catch {
    // 忽略
  }
}

const chatDraft = loadChatDraft();

export const promptStore = useStore<PromptState>({
  mode: 'image',
  reverseMode: loadReverseState().reverseMode,
  reverseThreshold: loadReverseState().reverseThreshold,
  reversedStructured: loadReversedStructured(),
  imageBase64: null,
  imageName: '',
  text: '',
  result: null,
  status: '',
  autoDraw: false,
  previewPrompt: chatDraft.previewPrompt,
  reversedDescription: '',
  previewDetails: chatDraft.previewDetails,
  previewImage: chatDraft.previewImage,
  busyStage: 'idle',
});

function apiErrorMessage(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
  return detail || (error instanceof Error ? error.message : fallback);
}

// 图片反推提示词
export async function fromImage(): Promise<void> {
  if (!promptStore.imageBase64) {
    promptStore.status = '请先选择图片';
    return;
  }
  promptStore.status = '正在识别图片...';
  promptStore.result = null;
  try {
    const { data } = await api.post<PromptAgentResult>('/prompt/from-image', {
      image_base64: promptStore.imageBase64,
      filename: promptStore.imageName || 'image.png',
      mode: promptStore.reverseMode,
      threshold: promptStore.reverseThreshold,
    });
    promptStore.result = data;
    promptStore.status = '识别完成';
  } catch (e) {
    promptStore.status = `识别失败：${apiErrorMessage(e, '请稍后重试')}`;
  }
}

// 自然语言生成提示词
export async function fromText(): Promise<void> {
  const text = promptStore.text.trim();
  if (!text) {
    promptStore.status = '请先输入描述';
    return;
  }
  promptStore.status = '正在生成提示词...';
  promptStore.result = null;
  try {
    const { data } = await api.post<PromptAgentResult>('/prompt/from-text', { text });
    promptStore.result = data;
    promptStore.status = '生成完成';
  } catch (e) {
    promptStore.status = `生成失败：${apiErrorMessage(e, '请稍后重试')}`;
  }
}

// 发送到绘画区，可选自动开始生成
export function sendToDraw(): void {
  const result = promptStore.result;
  const prompt = result?.prompt;
  if (!prompt) {
    promptStore.status = '请先生成提示词';
    return;
  }
  if (drawStore.groups.length === 0) {
    drawStore.groups = [createDrawGroup('', 'group-1', 'legacy')];
  }
  const current = drawStore.groups[0];
  const slotTags = result?.slot_tags;
  const total = result?.analysis?.counts?.total;
  // 多人图没有角色映射，仍走 legacy，避免把所有人塞进 characters[0]。
  const multiPerson = typeof total === 'number' && total > 1;
  const structuredDocument =
    !multiPerson && promptStore.reversedStructured && slotTags && hasAnySlotTag(slotTags)
      ? buildStructuredDocumentFromSlotTags(slotTags, prompt, drawStore.negativePrompt)
      : null;
  const commit = () => {
    if (!structuredDocument) {
      // 分支 A：没有分槽标签（文生图）或开关关闭，保持旧行为；文档写成真正的 legacy，
      // 避免旧结构化内容残留、resolver 按空文档拼出空提示词。
      promptStore.status = '';
      drawStore.groups = [
        {
          ...current,
          prompt,
          mode: 'legacy',
          prompt_document: createLegacyDocument(prompt, drawStore.negativePrompt),
        },
      ];
    } else {
      // 分支 B：分槽标签映射成结构化文档。
      promptStore.status = '';
      drawStore.groups = [{ ...current, prompt, mode: 'structured', prompt_document: structuredDocument }];
    }
    uiStore.activeTab = 'draw';
    if (promptStore.autoDraw) {
      void runDraw();
    }
  };
  // 分支 C：绘画区已有结构化文档时先确认，取消则保留原文档和草稿，不覆盖、不自动出图。
  if (current.mode === 'structured' && !isPromptDocumentEmpty(current.prompt_document)) {
    Modal.confirm({
      title: '覆盖绘画区文档',
      content: '绘画区已有结构化文档，发送后会替换为新内容并清空当前草稿。确定替换吗？',
      okText: '替换',
      cancelText: '取消',
      onOk: commit,
      onCancel: () => {
        promptStore.status = '已取消，保留绘画区原文档';
      },
    });
    return;
  }
  commit();
}

// 用当前 details 重新生成分槽标签（不重新看图）；返回是否成功，失败时不覆盖用户草稿。
export async function regenerateFromCaption(details: PromptCaptionDetails): Promise<boolean> {
  promptStore.status = '正在重新生成标签...';
  try {
    const { data } = await api.post<PromptAgentResult>('/prompt/from-caption', {
      details,
      wd14_tags: promptStore.result?.analysis?.wd14?.tags || [],
      rating: promptStore.result?.analysis?.rating || 'sfw',
    });
    promptStore.result = { ...(promptStore.result || {}), ...data };
    promptStore.status = '标签已更新';
    return true;
  } catch (e) {
    promptStore.status = `重新生成失败：${apiErrorMessage(e, '请稍后重试')}`;
    return false;
  }
}

// 对话工作台：首轮图片反推写入工作态。
// details 是原始快照，不随 refine 同步；refine 只更新 previewPrompt。
export function applyReversedResult(result: PromptAgentResult): void {
  const prompt = (result.prompt || '').trim();
  if (!prompt) return;
  promptStore.previewPrompt = prompt;
  const description = (result.description || '').trim();
  if (description) promptStore.reversedDescription = description;
  if (result.details) promptStore.previewDetails = result.details;
  saveChatDraft({ previewPrompt: promptStore.previewPrompt, previewDetails: promptStore.previewDetails });
}

// 对话工作台：单轮细化。失败只报错，不回退到查库对话——查库结果会覆盖当前工作态。
export async function refinePreviewPrompt(requirements: string): Promise<string | null> {
  const prompt = promptStore.previewPrompt.trim();
  if (!prompt) return null;
  promptStore.busyStage = 'refining';
  promptStore.status = '正在按你的要求修改...';
  try {
    const { data } = await api.post<{ prompt?: string; prompt_translation?: string }>(
      '/prompt-agent/refine',
      {
        description: promptStore.reversedDescription,
        prompt,
        requirements: requirements.trim(),
      },
    );
    const next = String(data.prompt || '').trim();
    if (next) promptStore.previewPrompt = next;
    saveChatDraft({ previewPrompt: promptStore.previewPrompt });
    promptStore.status = '已更新提示词';
    return next || null;
  } catch (e) {
    promptStore.status = `细化失败：${apiErrorMessage(e, '请稍后重试')}`;
    return null;
  } finally {
    promptStore.busyStage = 'idle';
  }
}
