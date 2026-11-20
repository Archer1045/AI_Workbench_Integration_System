// 图片反推的公共入口：File → base64 → /prompt/from-image（JSON 协议）。
// 表单反推与对话工作台共用，避免两处各写一遍编码逻辑。
import { api, type PromptAgentResult } from '../api';

export type ReverseImageFolder = 'default' | 'chat';

export interface ReverseImageInput {
  imageBase64: string;
  filename: string;
  mode?: 'hybrid' | 'wd14' | 'vlm';
  threshold?: number;
  /** 原图保存子目录：表单反推用 default，对话工作台用 chat */
  folder?: ReverseImageFolder;
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      const comma = raw.indexOf(',');
      resolve(comma >= 0 ? raw.slice(comma + 1) : raw);
    };
    reader.onerror = () => reject(reader.error ?? new Error('读取图片失败'));
    reader.readAsDataURL(file);
  });
}

export async function reverseImage(input: ReverseImageInput): Promise<PromptAgentResult> {
  const { data } = await api.post<PromptAgentResult>('/prompt/from-image', {
    image_base64: input.imageBase64,
    filename: input.filename,
    mode: input.mode ?? 'hybrid',
    threshold: input.threshold ?? 0.35,
    folder: input.folder ?? 'default',
  });
  return data;
}
