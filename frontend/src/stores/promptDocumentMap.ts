// 反推结果（分槽标签）到结构化提示词文档的映射
import type { PromptDocumentV1, PromptSlotTag, PromptSlotTags } from '../api';
import { createEmptyStructuredDocument, normalizePromptDocument } from '../promptDocument';

export const SLOT_TAG_ORDER = [
  'quality',
  'appearance',
  'clothing',
  'pose_or_action',
  'expression',
  'scene',
  'lighting',
  'style',
  'camera',
  'negative',
] as const;

export type SlotTagKey = (typeof SLOT_TAG_ORDER)[number];

export function slotTagList(slotTags: PromptSlotTags | null | undefined, slot: SlotTagKey): string[] {
  const items = (slotTags?.[slot] || []) as PromptSlotTag[];
  return items.map((item) => item.tag).filter(Boolean);
}

// 分槽标签里任一槽位有 tag 才算「有数据」；空数组的槽位不能当成有内容（JS 里 {} 为真）。
export function hasAnySlotTag(slotTags?: PromptSlotTags | null): boolean {
  if (!slotTags) return false;
  // negative 不算正向内容，只有负面标签时不应拼出空的正向结构化文档。
  return SLOT_TAG_ORDER.some((slot) => slot !== 'negative' && slotTagList(slotTags, slot).length > 0);
}

export function buildStructuredDocumentFromSlotTags(
  slotTags: PromptSlotTags,
  prompt: string,
  negativePrompt = '',
): PromptDocumentV1 {
  const document = createEmptyStructuredDocument();
  const character = document.characters[0];
  if (character) {
    character.appearance = { ...character.appearance, tags: slotTagList(slotTags, 'appearance') };
    character.clothing = { ...character.clothing, tags: slotTagList(slotTags, 'clothing') };
    character.pose_or_action = { ...character.pose_or_action, tags: slotTagList(slotTags, 'pose_or_action') };
    character.expression = { ...character.expression, tags: slotTagList(slotTags, 'expression') };
  }
  document.global = {
    ...document.global,
    quality: { ...document.global.quality, tags: slotTagList(slotTags, 'quality') },
    style: { ...document.global.style, tags: slotTagList(slotTags, 'style') },
    scene: { ...document.global.scene, tags: slotTagList(slotTags, 'scene') },
    lighting: { ...document.global.lighting, tags: slotTagList(slotTags, 'lighting') },
  };
  document.negative = {
    ...document.negative,
    content: { ...document.negative.content, tags: slotTagList(slotTags, 'negative') },
  };
  document.raw_override = { prompt, negative_prompt: negativePrompt };
  return normalizePromptDocument(document);
}
