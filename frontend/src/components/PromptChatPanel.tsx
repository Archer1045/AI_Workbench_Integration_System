import { useState, useRef, useEffect } from 'react';
import { Button, Input, Space, Tag, message } from 'antd';
import { SendOutlined, UploadOutlined } from '@ant-design/icons';
import { uiStore } from '../stores/ui';
import { api } from '../api';
import { applyReversedResult, clearChatDraft, loadChatDraft, promptStore, refinePreviewPrompt, saveChatDraft } from '../stores/prompt';
import { fileToBase64, reverseImage } from '../stores/promptImage';

type Message = {
  role: 'user' | 'assistant';
  content: string;
  imageUrl?: string;
  imageName?: string;
  retryable?: boolean;
  prompt?: string;
  promptTranslation?: string;
  tags?: { tag: string; category: string; post_count: number; exists: boolean }[];
  toolCalls?: { tool: string; args: Record<string, unknown>; result: Record<string, unknown> }[];
  elapsedMs?: number;
  marks?: Record<string, number>;
};

const EXAMPLES = [
  '配一个企业的提示词',
  '伊蕾娜 魔女装',
  '给我配个办公室风格的角色',
  '查一下 grey_hair 这个 tag',
];

const REFINE_EXAMPLES = ['把床去掉', '换成黑色内衣', '背景改成纯白', '头发改成银色'];

export default function PromptChatPanel() {
  const [messages, setMessages] = useState<Message[]>(() => loadChatDraft().messages);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  // 最近一次上传的图片（仅内存）：识别失败时用来重试，刷新后失效。
  const lastUploadRef = useRef<{ base64: string; name: string } | null>(null);

  useEffect(() => {
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages, loading]);

  // 对话只存文本与图片文件名，blob URL 刷新即失效，不能进 localStorage。
  useEffect(() => {
    saveChatDraft({
      messages: messages.map((item) => ({ role: item.role, content: item.content, imageName: item.imageName })),
    });
  }, [messages]);

  const reset = () => {
    setMessages([]);
    setInput('');
    lastUploadRef.current = null;
    promptStore.previewPrompt = '';
    promptStore.reversedDescription = '';
    promptStore.previewDetails = null;
    promptStore.previewImage = null;
    clearChatDraft();
  };

  // 反推一张图：成功写右侧预览，失败留一条可重试的提示。
  const runReverse = async (imageBase64: string, name: string) => {
    promptStore.busyStage = 'reversing';
    promptStore.status = '正在识别图片...';
    try {
      const result = await reverseImage({ imageBase64, filename: name, folder: 'chat' });
      applyReversedResult(result);
      const prompt = String(result.prompt || '').trim();
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: prompt
            ? '识别完成，提示词已放到右侧预览。可以继续说哪里不对，例如「把床去掉」「换成黑色内衣」。'
            : '没识别出可用提示词，可以换一张或先手动填右侧的提示词。',
          prompt: prompt || undefined,
          promptTranslation: result.prompt_translation || undefined,
        },
      ]);
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      promptStore.status = `识别失败：${detail || '请稍后重试'}`;
      message.error(detail || '图片识别失败');
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: `识别失败：${detail || '请稍后重试'}`,
          retryable: true,
        },
      ]);
    } finally {
      promptStore.busyStage = 'idle';
    }
  };

  // 失败重试：沿用最近一次上传的图片，不要求重新选文件。
  const retryReverse = async () => {
    const last = lastUploadRef.current;
    if (!last || uploading || loading) return;
    setUploading(true);
    setMessages((prev) => {
      // 失败提示永远追加在末尾，直接去掉最后一条即可。
      const last = prev[prev.length - 1];
      return last && last.retryable ? prev.slice(0, -1) : prev;
    });
    await runReverse(last.base64, last.name);
    setUploading(false);
  };

  // 上传图片 → 反推提示词 → 放进右侧预览，后续对话走单轮细化。
  const pickImage = async (file: File) => {
    if (uploading || loading) return;
    setUploading(true);
    setMessages((prev) => [
      ...prev,
      { role: 'user', content: `上传图片：${file.name}`, imageUrl: URL.createObjectURL(file), imageName: file.name },
    ]);
    try {
      const imageBase64 = await fileToBase64(file);
      lastUploadRef.current = { base64: imageBase64, name: file.name };
      await runReverse(imageBase64, file.name);
    } finally {
      setUploading(false);
    }
  };

  const send = async (text?: string) => {
    const content = (text ?? input).trim();
    if (!content || loading) return;
    setInput('');
    setLoading(true);
    const nextMessages: Message[] = [...messages, { role: 'user', content }];

    // 已有反推提示词时走单轮细化；失败也不回退查库，避免查库结果覆盖当前工作。
    if (promptStore.previewPrompt) {
      setMessages(nextMessages);
      try {
        const refined = await refinePreviewPrompt(content);
        const failure = promptStore.status;
        setMessages([
          ...nextMessages,
          {
            role: 'assistant',
            content: refined ? `已按「${content}」调整` : failure || '这次没改成，换个说法再试',
            prompt: refined || undefined,
          },
        ]);
      } finally {
        setLoading(false);
      }
      return;
    }

    setMessages(nextMessages);
    try {
      const response = await api.post('/prompt-agent/chat', {
        messages: nextMessages.map((item) => ({ role: item.role, content: item.content })),
      });
      const data = response.data;
      const assistantMessage: Message = {
        role: 'assistant',
        content: String(data.reply ?? ''),
        prompt: data.prompt || undefined,
        promptTranslation: data.prompt_translation || undefined,
        tags: data.tags || [],
        toolCalls: data.tool_calls || [],
        elapsedMs: Number(data.elapsed_ms) || 0,
        marks: data.marks || {},
      };
      setMessages([...nextMessages, assistantMessage]);

      // 翻译异步补齐，不阻塞主回复
      if (assistantMessage.prompt) {
        const promptText = assistantMessage.prompt;
        void api
          .post('/prompt-agent/translate', { text: promptText })
          .then((translated) => {
            const value = String(translated.data?.translation ?? '').trim();
            if (!value) return;
            setMessages((prev) =>
              prev.map((item) =>
                item.prompt === promptText ? { ...item, promptTranslation: value } : item,
              ),
            );
          })
          .catch(() => {
            /* 翻译失败不影响主流程 */
          });
      }
    } catch (error) {
      message.error(`请求失败：${error instanceof Error ? error.message : String(error)}`);
      setMessages(nextMessages);
    } finally {
      setLoading(false);
    }
  };

  const applyToDraw = (prompt?: string) => {
    if (!prompt) return;
    window.localStorage.setItem('prompt-agent:last-prompt', prompt);
    message.success('已保存，去绘画页点「应用提示词」即可填入');
  };

  const refineMode = Boolean(promptStore.previewPrompt);

  return (
    <div className="prompt-chat">
      <div className="prompt-chat-head">
        <div>
          <h2>提示词 Agent</h2>
          <p>{refineMode ? '说哪里不对，我按当前提示词改' : '说角色名或描述，我会查库并拼好提示词'}</p>
        </div>
        <Space>
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            style={{ display: 'none' }}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (file) void pickImage(file);
            }}
          />
          <Button
            size="small"
            icon={<UploadOutlined />}
            loading={uploading}
            disabled={loading}
            onClick={() => fileRef.current?.click()}
          >
            上传图片
          </Button>
          <Button size="small" onClick={reset} disabled={!messages.length || loading || uploading}>
            清空对话
          </Button>
        </Space>
      </div>

      <div className="prompt-chat-list" ref={listRef}>
        {messages.length === 0 ? (
          <div className="prompt-chat-empty">
            <p>{refineMode ? '当前可以这样说：' : '试着这样说：'}</p>
            <Space wrap>
              {(refineMode ? REFINE_EXAMPLES : EXAMPLES).map((item) => (
                <Tag key={item} className="prompt-chat-example" onClick={() => void send(item)}>
                  {item}
                </Tag>
              ))}
            </Space>
          </div>
        ) : null}

        {messages.map((item, index) => (
          <div key={index} className={`prompt-msg ${item.role}`}>
            <div className="prompt-msg-avatar">{item.role === 'user' ? '你' : '渔'}</div>
            <div className="prompt-msg-body">
              <div className="prompt-msg-text">{item.content}</div>

              {item.imageUrl ? (
                <img
                  className="prompt-msg-image"
                  src={item.imageUrl}
                  alt="上传的图片"
                  onClick={() => window.open(item.imageUrl, '_blank')}
                />
              ) : item.imageName ? (
                <div className="prompt-msg-image-note">图片已上传：{item.imageName}（刷新后不再显示缩略图）</div>
              ) : null}

              {item.retryable ? (
                <Button size="small" loading={uploading} onClick={() => void retryReverse()}>
                  重试识别
                </Button>
              ) : null}

              {item.toolCalls?.length ? (
                <div className="prompt-tool-calls">
                  {item.toolCalls.map((call, callIndex) => (
                    <div key={callIndex} className="prompt-tool-call">
                      <b>{call.tool}</b>
                      <span>({JSON.stringify(call.args)})</span>
                    </div>
                  ))}
                </div>
              ) : null}

              {item.role === 'assistant' && item.elapsedMs ? (
                <div className="prompt-elapsed" title={Object.entries(item.marks || {})
                  .map(([key, value]) => `${key}: ${value}ms`)
                  .join('\n')}>
                  查库 {(item.elapsedMs / 1000).toFixed(2)}s
                  {item.prompt && !item.promptTranslation ? ' · 翻译中…' : ''}
                </div>
              ) : null}

              {item.prompt ? (
                <div className="prompt-result">
                  <div className="prompt-result-row">
                    <span>提示词</span>
                    <Button size="small" type="link" onClick={() => void navigator.clipboard.writeText(item.prompt ?? '')}>
                      复制
                    </Button>
                  </div>
                  <code>{item.prompt}</code>
                  {item.promptTranslation ? (
                    <>
                      <div className="prompt-result-row" style={{ marginTop: 6 }}>
                        <span>翻译</span>
                      </div>
                      <code className="prompt-translation">{item.promptTranslation}</code>
                    </>
                  ) : null}
                  {item.tags?.length ? (
                    <div className="prompt-tag-list">
                      {item.tags.map((tag) => (
                        <Tag
                          key={tag.tag}
                          color={tag.exists ? 'blue' : 'red'}
                          title={tag.exists ? `${tag.category} · ${tag.post_count} 帖` : '库中不存在'}
                        >
                          {tag.tag}
                        </Tag>
                      ))}
                    </div>
                  ) : null}
                  <Space style={{ marginTop: 8 }}>
                    <Button size="small" type="primary" onClick={() => applyToDraw(item.prompt)}>
                      应用到绘画页
                    </Button>
                    <Button size="small" onClick={() => void navigator.clipboard.writeText(item.prompt ?? '')}>
                      复制提示词
                    </Button>
                  </Space>
                </div>
              ) : null}
            </div>
          </div>
        ))}

        {loading || uploading ? (
          <div className="prompt-msg assistant">
            <div className="prompt-msg-avatar">渔</div>
            <div className="prompt-msg-body">
              <div className="prompt-msg-text prompt-thinking">
                {uploading ? '正在识别图片…' : refineMode ? '正在按你的要求修改…' : '正在查库…'}
              </div>
            </div>
          </div>
        ) : null}
      </div>

      <div className="prompt-chat-composer">
        <Input.TextArea
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onPressEnter={(event) => {
            if (!event.shiftKey) {
              event.preventDefault();
              void send();
            }
          }}
          placeholder={
            refineMode
              ? '说哪里不对，例如「把床去掉」「换成黑色内衣」'
              : '说角色名或描述，例如「企业 办公室风格」'
          }
          autoSize={{ minRows: 1, maxRows: 4 }}
        />
        <Button type="primary" icon={<SendOutlined />} loading={loading} onClick={() => void send()}>
          发送
        </Button>
      </div>
      <div className="prompt-chat-hint">
        {refineMode
          ? '提示：右边预览用的是绘画页当前的模型和参数，分辨率只取 1080×1920 或 1920×1080。'
          : '提示：说角色名会自动查外貌与服装；天气、股价这类实时信息我拿不到，会直接说明。'}
      </div>
    </div>
  );
}
