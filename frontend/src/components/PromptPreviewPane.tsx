// 对话工作台右侧预览：当前提示词 → 单张出图 → 结果展示。
// 生成参数读绘画页当前配置，只把分辨率限制在 1080x1920 / 1920x1080 两档。
import { useState } from 'react';
import { Button, Input, Radio, Space, message } from 'antd';
import { api } from '../api';
import { drawStore } from '../stores/draw';
import { promptStore, saveChatDraft } from '../stores/prompt';

interface DrawResponse {
  image_url?: string;
  saved_path?: string;
  seed?: number;
  elapsed?: number;
  record_id?: number;
}

type PreviewOrientation = 'portrait' | 'landscape';

const ORIENTATIONS: { label: string; value: PreviewOrientation }[] = [
  { label: '1080×1920 竖屏', value: 'portrait' },
  { label: '1920×1080 横屏', value: 'landscape' },
];

export default function PromptPreviewPane() {
  const [orientation, setOrientation] = useState<PreviewOrientation>('portrait');
  const prompt = promptStore.previewPrompt;
  const image = promptStore.previewImage;
  const drawing = promptStore.busyStage === 'drawing';

  const generate = async () => {
    const text = promptStore.previewPrompt.trim();
    if (!text) {
      message.warning('先在上传图片后拿到提示词，或手动填写');
      return;
    }
    promptStore.busyStage = 'drawing';
    promptStore.status = '正在生成预览...';
    const startedAt = Date.now();
    try {
      const { data } = await api.post<DrawResponse>('/draw', {
        model: drawStore.model,
        prompt: text,
        negative_prompt: drawStore.negativePrompt || '',
        loras: drawStore.loras,
        width: orientation === 'portrait' ? 1080 : 1920,
        height: orientation === 'portrait' ? 1920 : 1080,
        steps: drawStore.steps ?? undefined,
        cfg: drawStore.cfg,
        lora_strength_model: drawStore.loraStrengthModel,
        lora_strength_clip: drawStore.loraStrengthClip,
        lora_strengths: drawStore.loraStrengths,
      });
      promptStore.previewImage = {
        url: data.image_url || '',
        savedPath: data.saved_path,
        seed: data.seed,
        elapsed: data.elapsed ?? Math.round((Date.now() - startedAt) / 100) / 10,
        recordId: data.record_id,
      };
      saveChatDraft({ previewImage: promptStore.previewImage });
      promptStore.status = '预览已生成';
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      promptStore.status = `预览生成失败：${detail || '请稍后重试'}`;
      message.error(detail || '预览生成失败');
    } finally {
      promptStore.busyStage = 'idle';
    }
  };

  return (
    <aside className="prompt-preview">
      <div className="prompt-preview-head">
        <h3>预览</h3>
        <Space size={8}>
          <span className="prompt-preview-hint">用当前提示词出一张</span>
          <Button
            size="small"
            type="link"
            disabled={!prompt.trim()}
            onClick={() => {
              void navigator.clipboard.writeText(promptStore.previewPrompt.trim());
              message.success('提示词已复制');
            }}
          >
            复制
          </Button>
        </Space>
      </div>
      <Input.TextArea
        value={prompt}
        onChange={(event) => {
          promptStore.previewPrompt = event.target.value;
          saveChatDraft({ previewPrompt: event.target.value });
        }}
        autoSize={{ minRows: 4, maxRows: 8 }}
        placeholder="当前提示词显示在这里，可以手动修改"
      />
      <Space direction="vertical" size={8} style={{ width: '100%', marginTop: 10 }}>
        <Radio.Group
          value={orientation}
          onChange={(event) => setOrientation(event.target.value as PreviewOrientation)}
          optionType="button"
          size="small"
          options={ORIENTATIONS}
        />
        <Button type="primary" block loading={drawing} onClick={() => void generate()}>
          {image?.url ? '重新生成预览' : '生成预览'}
        </Button>
      </Space>
      <div className="prompt-preview-stage">
        {image?.url ? (
          <>
            <img src={image.url} alt="预览" />
            <div className="prompt-preview-meta">
              <span>seed {image.seed ?? '-'}</span>
              <span>{image.elapsed ?? '-'}s</span>
              {image.recordId ? <span>#{image.recordId}</span> : null}
            </div>
          </>
        ) : (
          <div className="prompt-preview-empty">{drawing ? '正在生成…' : '还没有预览图'}</div>
        )}
      </div>
    </aside>
  );
}
