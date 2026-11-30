// 训练页：训练配置、启动/停止/续训、进度、loss 曲线、日志、训练中测试
// 从 TrainPanel 拆出的训练标签页，配置项与旧页保持同一份 localStorage 持久化
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Col,
  Collapse,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Popconfirm,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Statistic,
  Tag,
  Tooltip,
  message,
} from 'antd';
import {
  PlayCircleOutlined,
  ReloadOutlined,
  SearchOutlined,
  StarFilled,
  StarOutlined,
} from '@ant-design/icons';
import {
  api,
  type LoraItem,
  type MergeJob,
  type ModelSlots,
  type TrainProbeItem,
  type TrainProbes,
  type TrainingJob,
  type TrainingOutput,
} from '../../api';
import { drawStore } from '../../stores/draw';
import { getRuntimeConfig } from '../../stores/runtimeConfig';
import { loadTrainState, saveTrainState, type TrainPersistState } from '../../stores/trainPersist';
import { buildTrainingOutputGroups, toggleFavoriteName, type TrainingOutputKind } from '../../trainOutputTools';
import { loadStoredStringArray } from './compareStorage';

type TrainFormValues = TrainPersistState & {
  textEncoder?: string;
  vae?: string;
};

const VRAM_PRESETS = [
  { label: '8GB', detail: '768 / batch 1 / 累积 16', resolution: 768, batch: 1, accumulation: 16 },
  { label: '12GB', detail: '832 / batch 1 / 累积 24', resolution: 832, batch: 1, accumulation: 24 },
  { label: '16GB', detail: '1024 / batch 1 / 累积 32', resolution: 1024, batch: 1, accumulation: 32 },
  { label: '24GB+', detail: '1024 / batch 2 / 累积 32', resolution: 1024, batch: 2, accumulation: 32 },
];

const OUTPUT_FAVORITES_KEY = 'rider-studio:train-output-favorites-v1';
const TRAIN_OUTPUT_PAGE_SIZE = 20;

function baseName(path: string): string {
  return path ? path.split(/[\\/]/).pop() || path : '未选择';
}

function LossChart({ items }: { items?: { step: number; loss: number }[] }) {
  const points = (items ?? []).slice(-200);
  if (points.length < 2) {
    return <div className="train-status-text">暂无 loss 数据</div>;
  }
  const width = 720;
  const height = 160;
  const pad = 24;
  const steps = points.map((point) => point.step);
  const losses = points.map((point) => point.loss);
  const minStep = Math.min(...steps);
  const maxStep = Math.max(...steps);
  const minLoss = Math.min(...losses);
  const maxLoss = Math.max(...losses);
  const stepSpan = maxStep - minStep || 1;
  const lossSpan = maxLoss - minLoss || 1;
  const coords = points
    .map((point) => {
      const x = pad + ((point.step - minStep) / stepSpan) * (width - pad * 2);
      const y = height - pad - ((point.loss - minLoss) / lossSpan) * (height - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(' ');
  return (
    <svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label="loss 曲线">
      <polyline points={coords} fill="none" stroke="#1677ff" strokeWidth="1.5" />
    </svg>
  );
}

export default function TrainRunPanel() {
  const [form] = Form.useForm<TrainFormValues>();
  const initial = useMemo(() => loadTrainState(), []);
  const trainConfig = getRuntimeConfig().train;
  const [modelSlots, setModelSlots] = useState<ModelSlots | null>(null);
  const [job, setJob] = useState<TrainingJob | null>(null);
  const [probeItems, setProbeItems] = useState<TrainProbeItem[]>([]);
  const [history, setHistory] = useState<TrainingJob[]>([]);
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [unknownArchOpen, setUnknownArchOpen] = useState(false);
  const [unknownArchDetail, setUnknownArchDetail] = useState('');
  const [probeEnabled, setProbeEnabled] = useState(false);
  const [probeStepsText, setProbeStepsText] = useState('');
  const [probePrompt, setProbePrompt] = useState('');
  const [probeSeed, setProbeSeed] = useState(42);
  const [outputs, setOutputs] = useState<TrainingOutput[]>([]);
  const [lorasList, setLorasList] = useState<LoraItem[]>([]);
  const [lorasLoading, setLorasLoading] = useState(false);
  const [copying, setCopying] = useState('');
  const [highlightName, setHighlightName] = useState('');
  const [outputFilter, setOutputFilter] = useState<TrainingOutputKind>('all');
  const [outputSearch, setOutputSearch] = useState('');
  const [outputFavorites, setOutputFavorites] = useState<string[]>(() =>
    loadStoredStringArray(OUTPUT_FAVORITES_KEY),
  );
  const [outputPage, setOutputPage] = useState(1);
  const [expandedOutputFamilies, setExpandedOutputFamilies] = useState<string[]>([]);
  const [mergeSourceA, setMergeSourceA] = useState('');
  const [mergeSourceB, setMergeSourceB] = useState('');
  const [mergeRatioA, setMergeRatioA] = useState(trainConfig.merge_ratio_default);
  const [mergeRatioB, setMergeRatioB] = useState(trainConfig.merge_ratio_default);
  const [mergeOutputName, setMergeOutputName] = useState('');
  const [mergeOverwrite, setMergeOverwrite] = useState(false);
  const [mergeJob, setMergeJob] = useState<MergeJob | null>(null);
  const unknownArchConfirmRef = useRef(false);
  const watchedDit = Form.useWatch('dit', form);
  const watchedTextEncoder = Form.useWatch('textEncoder', form);
  const watchedVae = Form.useWatch('vae', form);
  const watchedResolution = Form.useWatch('resolution', form);
  const watchedMaxSteps = Form.useWatch('maxSteps', form);
  const watchedOutputName = Form.useWatch('outputName', form);

  useEffect(() => {
    api
      .get<ModelSlots>('/train/model-slots')
      .then(({ data }) => {
        setModelSlots(data);
        const base = data.slots.base.default;
        const textEncoder = data.slots.text_encoder.default;
        const vae = data.slots.vae.default;
        form.setFieldsValue({
          dit: form.getFieldValue('dit') || base || '',
          textEncoder: form.getFieldValue('textEncoder') || textEncoder || '',
          vae: form.getFieldValue('vae') || vae || '',
        });
      })
      .catch(() => {
        // 模型槽位扫描失败时保留手填路径
      });
  }, [form]);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const { data } = await api.get<TrainingJob>('/train/training');
        if (!alive) return;
        const next = data && data.job_id ? data : null;
        setJob(next);
        if (next?.job_id && next.probe?.enabled) {
          const probes = await api.get<TrainProbes>(`/train/probes/${next.job_id}`);
          if (alive) setProbeItems(probes.data.items ?? []);
        } else if (alive) {
          setProbeItems([]);
        }
      } catch {
        // 轮询失败静默，等下一轮
      }
    };
    void tick();
    const timer = window.setInterval(tick, 5000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    api
      .get<{ jobs: TrainingJob[] }>('/train/history?limit=20')
      .then(({ data }) => setHistory((data.jobs ?? []).slice(0, 8)))
      .catch(() => setHistory([]));
  }, [job?.status]);

  const estimateSeconds = useMemo(() => {
    if (!watchedResolution || !watchedMaxSteps) return null;
    const samples = history
      .filter((item) => item.resolution === watchedResolution)
      .filter((item) => (item.steps_total ?? 0) > 0 && (item.duration_seconds ?? 0) > 0)
      .map((item) => (item.duration_seconds ?? 0) / (item.steps_total ?? 1));
    if (samples.length < 3) return null;
    const sorted = [...samples].sort((left, right) => left - right);
    const median = sorted[Math.floor(sorted.length / 2)];
    return Math.round(median * watchedMaxSteps);
  }, [history, watchedResolution, watchedMaxSteps]);

  const drawingLoras = lorasList.filter((item) => item.compatible !== false);
  const outputGroups = buildTrainingOutputGroups(outputs, {
    search: outputSearch,
    kind: outputFilter,
    favorites: outputFavorites,
  });
  const filteredOutputFileCount = outputGroups.reduce((total, group) => total + group.items.length, 0);
  const outputPageCount = Math.max(1, Math.ceil(outputGroups.length / TRAIN_OUTPUT_PAGE_SIZE));
  const currentOutputPage = Math.min(outputPage, outputPageCount);
  const visibleOutputGroups = outputGroups.slice(
    (currentOutputPage - 1) * TRAIN_OUTPUT_PAGE_SIZE,
    currentOutputPage * TRAIN_OUTPUT_PAGE_SIZE,
  );
  const busy = copying !== '';

  const parseProbeSteps = (text: string): number[] => {
    const seen = new Set<number>();
    return text
      .split(/[,，\s]+/)
      .map((part) => Number(part))
      .filter((value) => Number.isFinite(value) && value > 0)
      .filter((value) => {
        if (seen.has(value)) return false;
        seen.add(value);
        return true;
      })
      .sort((left, right) => left - right);
  };

  const highlightRef = useRef<Record<string, HTMLDivElement | null>>({});

  const loadOutputs = () => {
    api
      .get<{ items: TrainingOutput[] }>('/train/outputs')
      .then((res) => setOutputs(res.data.items || []))
      .catch(() => setOutputs([]));
  };

  const loadLoras = () => {
    setLorasLoading(true);
    api
      .get<{ loras: LoraItem[] }>('/loras')
      .then((res) => {
        const list = res.data.loras || [];
        setLorasList(list);
        const usable = list.filter((item) => item.compatible !== false);
        if (!mergeSourceA && usable.length > 0) {
          const turbo = usable.find((item) => item.name.includes('anima-turbo-lora-v0.2'));
          const style =
            usable.find((item) => item.name.includes('my_nekojira_thea_turbo_comfy_v3')) || usable[1] || usable[0];
          setMergeSourceA(turbo?.name || usable[0].name);
          setMergeSourceB(style?.name || usable[0].name);
        }
      })
      .catch(() => setLorasList([]))
      .finally(() => setLorasLoading(false));
  };

  useEffect(() => {
    loadOutputs();
    loadLoras();
    // 只在挂载时读一次产物与 LoRA 列表，后续由刷新按钮触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 训练结束时产物目录会变化，自动刷新一次
  useEffect(() => {
    if (job?.status === 'done') loadOutputs();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);

  const toggleOutputFavorite = (name: string) => {
    setOutputFavorites((current) => toggleFavoriteName(current, name));
  };

  const handleCopy = async (name: string) => {
    setCopying(name);
    try {
      const { data } = await api.post<{ ok: boolean; filename: string }>('/train/copy-lora', { filename: name });
      drawStore.lorasVersion += 1;
      message.success(`已复制 ${data.filename}`);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '复制失败');
    } finally {
      setCopying('');
    }
  };

  const handleConvert = async (name: string) => {
    setCopying(name);
    try {
      const { data } = await api.post<{ ok: boolean; filename: string }>('/train/convert-lora', { filename: name });
      message.success(`已转换：${data.filename}`);
      setHighlightName(data.filename);
      loadOutputs();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '转换失败');
    } finally {
      setCopying('');
    }
  };

  const handleDeleteOutput = async (name: string) => {
    try {
      await api.delete(`/train/outputs/${encodeURIComponent(name)}`);
      message.success(`已删除 ${name}`);
      loadOutputs();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '删除失败');
    }
  };

  const handleDeleteLora = async (name: string) => {
    try {
      await api.delete(`/loras/${encodeURIComponent(name)}`);
      drawStore.lorasVersion += 1;
      message.success(`已删除 ${name}`);
      loadLoras();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '删除失败');
    }
  };

  const handleToggleProtect = async (item: LoraItem) => {
    try {
      await api.post(`/loras/${encodeURIComponent(item.name)}/${item.protected ? 'unprotect' : 'protect'}`);
      loadLoras();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '操作失败');
    }
  };

  const handleStartMerge = async () => {
    if (!mergeSourceA || !mergeSourceB) {
      message.warning('请选择两个源 LoRA');
      return;
    }
    if (!mergeOutputName.trim()) {
      message.warning('请填写输出名称');
      return;
    }
    setMergeJob({ job_id: '', status: 'running', output_file: null, error: null });
    try {
      const { data } = await api.post<MergeJob>('/train/merge-lora', {
        source_a: mergeSourceA,
        source_b: mergeSourceB,
        ratio_a: mergeRatioA,
        ratio_b: mergeRatioB,
        output_name: mergeOutputName.trim(),
        overwrite: mergeOverwrite,
      });
      setMergeJob({ ...data, status: 'running' });
      const poll = async (jobId: string) => {
        while (true) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const res = await api.get<MergeJob>(`/train/merge/${jobId}`);
          setMergeJob(res.data);
          if (res.data.status !== 'running') {
            if (res.data.status === 'done') {
              drawStore.lorasVersion += 1;
              loadLoras();
            }
            break;
          }
        }
      };
      void poll(data.job_id);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '合并启动失败');
      setMergeJob(null);
    }
  };

  const renderOutputRow = (item: TrainingOutput) => {
    const favorite = outputFavorites.includes(item.name);
    return (
      <div
        key={item.name}
        className={`train-output-row${highlightName === item.name ? ' active' : ''}`}
        ref={(element) => {
          highlightRef.current[item.name] = element;
        }}
      >
        <div className="train-output-name">
          <Tooltip title={favorite ? '取消收藏' : '收藏此产物'}>
            <Button
              type="text"
              size="small"
              className={`train-output-favorite${favorite ? ' is-favorite' : ''}`}
              aria-label={`${favorite ? '取消收藏' : '收藏'} ${item.name}`}
              icon={favorite ? <StarFilled /> : <StarOutlined />}
              onClick={() => toggleOutputFavorite(item.name)}
            />
          </Tooltip>
          <Tag color={item.name.endsWith('_comfy.safetensors') ? 'green' : 'orange'}>
            {item.name.endsWith('_comfy.safetensors') ? '可直接复制' : '未转换'}
          </Tag>
          <span>
            {item.name}（{item.size_mb}MB）
          </span>
        </div>
        <Space className="train-output-actions">
          {!item.name.endsWith('_comfy.safetensors') ? (
            <Button
              size="small"
              loading={copying === item.name}
              disabled={busy && copying !== item.name}
              onClick={() => void handleConvert(item.name)}
            >
              转换格式
            </Button>
          ) : null}
          <Button
            size="small"
            type="primary"
            loading={copying === item.name}
            disabled={busy && copying !== item.name}
            onClick={() => void handleCopy(item.name)}
          >
            复制到 LoRA 目录
          </Button>
          <Popconfirm title={`确认删除 ${item.name}？`} onConfirm={() => void handleDeleteOutput(item.name)}>
            <Button size="small" danger disabled={busy && copying !== item.name}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      </div>
    );
  };

  const handleStart = async (confirmed = false) => {
    let values: TrainFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    if (!String(values.outputName || '').trim()) {
      message.warning('请填写输出名');
      return;
    }
    if (!String(values.dit || '').trim()) {
      message.warning('请选择底模');
      return;
    }
    const probeSteps = parseProbeSteps(probeStepsText);
    if (probeEnabled) {
      if (!probeSteps.length) {
        message.warning('请填写训练中测试的步数');
        return;
      }
      if (!probePrompt.trim()) {
        message.warning('请填写训练中测试的提示词');
        return;
      }
      if (!values.maxSteps || values.maxSteps <= 1) {
        message.warning('训练中测试需要最大步数大于 1');
        return;
      }
    }
    const probes = {
      enabled: probeEnabled,
      steps: probeSteps,
      prompt: probePrompt,
      seed: probeSeed,
      width: values.resolution,
      height: values.resolution,
      gen_steps: 18,
      cfg: 1,
    };
    const payload = {
      output_name: values.outputName,
      dit: values.dit,
      resolution: values.resolution,
      repeats: values.repeats,
      batch_size: values.trainBatchSize,
      network_dim: values.networkDim,
      network_alpha: values.networkAlpha,
      learning_rate: values.learningRate,
      epochs: values.epochs,
      save_every: values.saveEvery,
      max_steps: values.maxSteps,
      auto_convert: values.autoConvert,
      optimizer_type: values.optimizerType,
      lr_scheduler: values.lrScheduler,
      mixed_precision: values.mixedPrecision,
      gradient_accumulation: values.gradientAccumulation,
      warmup_steps: values.warmupSteps,
      discrete_flow_shift: values.discreteFlowShift,
      gradient_checkpointing: values.gradientCheckpointing,
      cache_latents: values.cacheLatents,
      cache_latents_to_disk: values.cacheLatentsToDisk,
      save_state: values.saveState,
      shuffle_caption: values.shuffleCaption,
      keep_tokens: values.keepTokens,
      bucket_min_reso: values.bucketMinReso,
      bucket_max_reso: values.bucketMaxReso,
      bucket_reso_steps: values.bucketResoSteps,
      probes,
      model_slots: {
        base: values.dit,
        text_encoder: values.textEncoder || '',
        vae: values.vae || '',
      },
      confirmed_unknown_arch: confirmed || unknownArchConfirmRef.current,
    };
    setStarting(true);
    try {
      const { data } = await api.post<TrainingJob>('/train/start', payload);
      setJob(data);
      saveTrainState({
        ...initial,
        ...values,
      });
      message.success('训练已启动');
      unknownArchConfirmRef.current = false;
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      if (detail && detail.includes('MODEL_UNKNOWN_ARCH')) {
        setUnknownArchDetail(detail);
        setUnknownArchOpen(true);
      } else {
        message.error(detail || '训练启动失败');
      }
    } finally {
      setStarting(false);
    }
  };

  const handleStop = async () => {
    if (!job?.job_id) return;
    setStopping(true);
    try {
      await api.post('/train/training/stop', { job_id: job.job_id });
      message.success('已请求停止训练');
    } catch {
      message.error('停止失败');
    } finally {
      setStopping(false);
    }
  };

  const handleResume = async () => {
    if (!job?.job_id) return;
    setResuming(true);
    try {
      await api.post(`/train/training/${job.job_id}/resume`, {});
      message.success('已从最近检查点续训');
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '续训失败');
    } finally {
      setResuming(false);
    }
  };

  const applyVramPreset = (value: string) => {
    const preset = VRAM_PRESETS.find((item) => item.label === value);
    if (!preset) return;
    form.setFieldsValue({
      resolution: preset.resolution,
      trainBatchSize: preset.batch,
      gradientAccumulation: preset.accumulation,
    });
  };

  const progressPercent = job && job.steps_total ? Math.min(100, Math.round(((job.steps_done ?? 0) / job.steps_total) * 100)) : 0;
  const running = job?.status === 'running' || job?.status === 'probing';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card
        title="当前训练"
        extra={
          <Space>
            {running ? (
              <Button danger loading={stopping} onClick={() => void handleStop()}>
                停止训练
              </Button>
            ) : null}
            {!running && job && (job.resume_available ?? true) ? (
              <Button loading={resuming} onClick={() => void handleResume()}>
                从检查点续训
              </Button>
            ) : null}
          </Space>
        }
      >
        {job ? (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            <Space size={16} wrap>
              <Tag color={job.status === 'done' ? 'green' : job.status === 'error' ? 'red' : 'blue'}>{job.status}</Tag>
              <span className="train-status-text">任务：{job.output_name}</span>
              <span className="train-status-text">
                步数：{job.steps_done ?? 0} / {job.steps_total ?? 0}
              </span>
              {job.latest_loss !== undefined && job.latest_loss !== null ? (
                <span className="train-status-text">loss：{Number(job.latest_loss).toFixed(4)}</span>
              ) : null}
              {job.duration_seconds ? (
                <span className="train-status-text">用时：{Math.round(job.duration_seconds)} 秒</span>
              ) : null}
            </Space>
            <Progress percent={progressPercent} status={job.status === 'error' ? 'exception' : running ? 'active' : 'normal'} />
            {job.error ? <Alert type="error" showIcon message={job.error} /> : null}
            {job.probe?.enabled ? (
              <div>
                <div className="train-section-title">训练中测试</div>
                {probeItems.length ? (
                  <Space wrap>
                    {probeItems.map((item) => (
                      <figure key={`${item.step}-${item.image}`} style={{ margin: 0, textAlign: 'center' }}>
                        <img
                          src={item.image_url}
                          alt={`第 ${item.step} 步效果`}
                          style={{ width: 140, height: 220, objectFit: 'cover', borderRadius: 6, background: '#f3f4f6' }}
                        />
                        <figcaption className="train-status-text">第 {item.step} 步</figcaption>
                      </figure>
                    ))}
                  </Space>
                ) : (
                  <div className="train-status-text">训练到测试步数后会在这里出图。</div>
                )}
              </div>
            ) : null}
            <div>
              <div className="train-section-title">loss 曲线</div>
              <LossChart items={job.loss_history} />
            </div>
            {job.log ? (
              <div>
                <div className="train-section-title">训练日志</div>
                <pre
                  style={{
                    margin: 0,
                    maxHeight: 260,
                    overflow: 'auto',
                    background: '#fafafa',
                    border: '1px solid #f0f0f0',
                    borderRadius: 6,
                    padding: 10,
                    fontSize: 12,
                    lineHeight: 1.5,
                  }}
                >
                  {job.log}
                </pre>
              </div>
            ) : null}
          </Space>
        ) : (
          <div className="train-status-text">当前没有训练任务</div>
        )}
      </Card>

      <Card title="训练配置">
        <Descriptions size="small" column={3} style={{ marginBottom: 16 }}>
          <Descriptions.Item label="底模">{baseName(watchedDit ?? '')}</Descriptions.Item>
          <Descriptions.Item label="文本编码器">{baseName(watchedTextEncoder ?? '')}</Descriptions.Item>
          <Descriptions.Item label="VAE">{baseName(watchedVae ?? '')}</Descriptions.Item>
          <Descriptions.Item label="输出名">{watchedOutputName || '未填写'}</Descriptions.Item>
          <Descriptions.Item label="分辨率 / 最大步数">
            {watchedResolution ?? '-'} / {watchedMaxSteps ? watchedMaxSteps : '按轮次'}
          </Descriptions.Item>
          <Descriptions.Item label="保存位置">AI 训练目录 output</Descriptions.Item>
          <Descriptions.Item label="预计耗时">
            {estimateSeconds ? `${Math.max(1, Math.round(estimateSeconds / 60))} 分钟` : '历史样本不足'}
          </Descriptions.Item>
        </Descriptions>

        <Form<TrainFormValues>
          form={form}
          layout="vertical"
          initialValues={{
            ...initial,
            textEncoder: modelSlots?.slots.text_encoder.default ?? '',
            vae: modelSlots?.slots.vae.default ?? '',
          }}
        >
          <Row gutter={16}>
            <Col span={6}>
              <Form.Item label="显存预设">
                <Select
                  placeholder="按显卡选择"
                  allowClear
                  onChange={(value) => applyVramPreset(value)}
                  options={VRAM_PRESETS.map((item) => ({ value: item.label, label: `${item.label} · ${item.detail}` }))}
                />
              </Form.Item>
            </Col>
            <Col span={9}>
              <Form.Item label="底模" name="dit" rules={[{ required: true, message: '请选择底模' }]}>
                <Select
                  showSearch
                  placeholder="选择 .safetensors 底模"
                  options={(modelSlots?.slots.base.candidates ?? []).map((item) => ({
                    value: item.path,
                    label: item.name,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={9}>
              <Form.Item label="输出名" name="outputName" rules={[{ required: true, message: '请填写输出名' }]}>
                <Input placeholder="例如 my_character_v1" />
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item label="文本编码器" name="textEncoder" rules={[{ required: true, message: '请选择文本编码器' }]}>
                <Select
                  showSearch
                  options={(modelSlots?.slots.text_encoder.candidates ?? []).map((item) => ({
                    value: item.path,
                    label: item.usable ? item.name : `${item.name}（类型不匹配）`,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item label="VAE" name="vae" rules={[{ required: true, message: '请选择 VAE' }]}>
                <Select
                  showSearch
                  options={(modelSlots?.slots.vae.candidates ?? []).map((item) => ({
                    value: item.path,
                    label: item.usable ? item.name : `${item.name}（类型不匹配）`,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={4}>
              <Form.Item label="分辨率" name="resolution">
                <InputNumber min={trainConfig.resolution_min} max={trainConfig.resolution_max} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={3}>
              <Form.Item label="重复次数" name="repeats">
                <InputNumber min={trainConfig.repeats_min} max={trainConfig.repeats_max} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={3}>
              <Form.Item label="Batch" name="trainBatchSize">
                <InputNumber min={trainConfig.batch_size_min} max={trainConfig.batch_size_max} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={4}>
              <Form.Item label="梯度累积" name="gradientAccumulation">
                <InputNumber min={1} max={64} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={4}>
              <Form.Item label="Epochs" name="epochs">
                <InputNumber min={trainConfig.epochs_min} max={trainConfig.epochs_max} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={4}>
              <Form.Item label="最大步数" name="maxSteps">
                <InputNumber min={trainConfig.max_steps_min} max={trainConfig.max_steps_max} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>

          <Collapse
            size="small"
            items={[
              {
                key: 'advanced',
                label: '高级参数',
                children: (
                  <Row gutter={16}>
                    <Col span={4}>
                      <Form.Item label="网络维度" name="networkDim">
                        <InputNumber min={trainConfig.network_dim_min} max={trainConfig.network_dim_max} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="网络 Alpha" name="networkAlpha">
                        <InputNumber min={trainConfig.network_alpha_min} max={trainConfig.network_alpha_max} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={5}>
                      <Form.Item label="学习率" name="learningRate">
                        <InputNumber min={trainConfig.learning_rate_min} max={trainConfig.learning_rate_max} step={0.0001} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="保存间隔" name="saveEvery">
                        <InputNumber min={trainConfig.save_every_min} max={trainConfig.save_every_max} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="优化器" name="optimizerType">
                        <Select options={['AdamW8bit', 'AdamW', 'Lion', 'Adafactor'].map((value) => ({ value, label: value }))} />
                      </Form.Item>
                    </Col>
                    <Col span={3}>
                      <Form.Item label="调度器" name="lrScheduler">
                        <Select options={['cosine', 'linear', 'constant'].map((value) => ({ value, label: value }))} />
                      </Form.Item>
                    </Col>
                    <Col span={3}>
                      <Form.Item label="精度" name="mixedPrecision">
                        <Select options={['bf16', 'fp16', 'no'].map((value) => ({ value, label: value }))} />
                      </Form.Item>
                    </Col>
                    <Col span={3}>
                      <Form.Item label="Warmup" name="warmupSteps">
                        <InputNumber min={0} max={100000} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="Flow Shift" name="discreteFlowShift">
                        <InputNumber min={0.1} max={10} step={0.1} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="Keep Tokens" name="keepTokens">
                        <InputNumber min={0} max={100} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="Bucket 最小" name="bucketMinReso">
                        <InputNumber min={256} max={4096} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="Bucket 最大" name="bucketMaxReso">
                        <InputNumber min={256} max={4096} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={4}>
                      <Form.Item label="Bucket 步长" name="bucketResoSteps">
                        <InputNumber min={8} max={256} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col span={24}>
                      <Space size={24} wrap>
                        <Form.Item name="gradientCheckpointing" valuePropName="checked" noStyle>
                          <Checkbox>梯度检查点</Checkbox>
                        </Form.Item>
                        <Form.Item name="cacheLatents" valuePropName="checked" noStyle>
                          <Checkbox>缓存 Latent</Checkbox>
                        </Form.Item>
                        <Form.Item name="cacheLatentsToDisk" valuePropName="checked" noStyle>
                          <Checkbox>Latent 缓存到磁盘</Checkbox>
                        </Form.Item>
                        <Form.Item name="saveState" valuePropName="checked" noStyle>
                          <Checkbox>保存训练状态</Checkbox>
                        </Form.Item>
                        <Form.Item name="shuffleCaption" valuePropName="checked" noStyle>
                          <Checkbox>打乱标签顺序</Checkbox>
                        </Form.Item>
                        <Form.Item name="autoConvert" valuePropName="checked" noStyle>
                          <Checkbox>自动转换 LoRA</Checkbox>
                        </Form.Item>
                      </Space>
                    </Col>
                  </Row>
                ),
              },
            ]}
          />

          <div style={{ marginTop: 12 }}>
            <Checkbox checked={probeEnabled} onChange={(event) => setProbeEnabled(event.target.checked)}>
              训练中测试（每到一个检查点先出图再续训，总耗时会增加 10-20%）
            </Checkbox>
            {probeEnabled ? (
              <Space wrap style={{ marginTop: 8 }}>
                <Input
                  placeholder="测试步数，例如 50,100,150"
                  value={probeStepsText}
                  onChange={(event) => setProbeStepsText(event.target.value)}
                  style={{ width: 220 }}
                />
                <InputNumber
                  placeholder="Seed"
                  value={probeSeed}
                  onChange={(value) => setProbeSeed(Number(value ?? 42))}
                  style={{ width: 110 }}
                />
                <Input
                  placeholder="出图提示词"
                  value={probePrompt}
                  onChange={(event) => setProbePrompt(event.target.value)}
                  style={{ width: 480 }}
                />
              </Space>
            ) : null}
          </div>

          <div style={{ marginTop: 16 }}>
            <Button type="primary" loading={starting} onClick={() => void handleStart()}>
              开始训练
            </Button>
          </div>
        </Form>
      </Card>

      <Card title="最近训练" size="small">
        {history.length ? (
          <Space direction="vertical" style={{ width: '100%' }}>
            {history.map((item) => (
              <Space key={item.job_id} size={12} wrap>
                <Tag color={item.status === 'done' ? 'green' : item.status === 'error' ? 'red' : 'blue'}>{item.status}</Tag>
                <span className="train-status-text">{item.output_name}</span>
                <span className="train-status-text">
                  {item.steps_done ?? 0} / {item.steps_total ?? 0} 步
                </span>
                {item.duration_seconds ? (
                  <span className="train-status-text">{Math.round(item.duration_seconds / 60)} 分钟</span>
                ) : null}
                <span className="train-status-text">{item.created_at ?? ''}</span>
              </Space>
            ))}
          </Space>
        ) : (
          <div className="train-status-text">还没有训练记录</div>
        )}
      </Card>

      <Card
        title="训练产物"
        size="small"
        extra={
          <Space wrap>
            <Segmented
              value={outputFilter}
              options={[
                { label: '全部', value: 'all' },
                { label: '转换前', value: 'raw' },
                { label: '转换后', value: 'comfy' },
              ]}
              onChange={(value) => {
                setOutputFilter(value as TrainingOutputKind);
                setOutputPage(1);
                setExpandedOutputFamilies([]);
              }}
            />
            <Input
              allowClear
              className="train-output-search"
              prefix={<SearchOutlined />}
              placeholder="搜索产物或名称族"
              aria-label="搜索训练产物"
              value={outputSearch}
              onChange={(event) => {
                setOutputSearch(event.target.value);
                setOutputPage(1);
                setExpandedOutputFamilies([]);
              }}
            />
            <Button size="small" onClick={loadOutputs}>
              刷新
            </Button>
          </Space>
        }
      >
        {outputs.length === 0 ? (
          <div className="train-status-text">暂无训练产物</div>
        ) : outputGroups.length === 0 ? (
          <div className="train-status-text">没有符合搜索和筛选条件的产物</div>
        ) : (
          <>
            <div className="train-output-summary">
              <span>
                {outputGroups.length} 个名称族 · {filteredOutputFileCount} 个匹配文件
              </span>
              {outputFavorites.length > 0 ? <Tag color="gold">已收藏 {outputFavorites.length}</Tag> : null}
            </div>
            <Collapse
              ghost
              className="train-output-family-collapse"
              activeKey={expandedOutputFamilies}
              onChange={(keys) => setExpandedOutputFamilies(Array.isArray(keys) ? keys : [keys])}
              items={visibleOutputGroups.map((group) => ({
                key: group.key,
                label: (
                  <div className="train-output-family-title">
                    <strong>{group.label}</strong>
                    <Space size={4} wrap>
                      <Tag>{group.items.length} 个文件</Tag>
                      {group.favorite ? <Tag color="gold">收藏</Tag> : null}
                    </Space>
                  </div>
                ),
                children: <div className="train-outputs">{group.items.map(renderOutputRow)}</div>,
              }))}
            />
            {outputPageCount > 1 ? (
              <div className="train-output-pagination">
                <Pagination
                  size="small"
                  current={currentOutputPage}
                  pageSize={TRAIN_OUTPUT_PAGE_SIZE}
                  total={outputGroups.length}
                  showSizeChanger={false}
                  showTotal={(total) => `每页最多 ${TRAIN_OUTPUT_PAGE_SIZE} 个名称族，共 ${total} 个`}
                  onChange={(page) => {
                    setOutputPage(page);
                    setExpandedOutputFamilies([]);
                  }}
                />
              </div>
            ) : null}
          </>
        )}
      </Card>

      <Card title="LoRA 合并" size="small">
        <div className="train-config">
          <div className="train-field">
            <Tooltip title="第一个源 LoRA（如 anima-turbo-lora-v0.2）。">
              <span className="setting-label">源 A</span>
            </Tooltip>
            <Select
              style={{ width: '100%' }}
              value={mergeSourceA || undefined}
              options={drawingLoras.map((item) => ({ label: item.name, value: item.name }))}
              onChange={setMergeSourceA}
            />
          </div>
          <div className="train-field">
            <Tooltip title="第二个源 LoRA（如风格/角色 LoRA）。">
              <span className="setting-label">源 B</span>
            </Tooltip>
            <Select
              style={{ width: '100%' }}
              value={mergeSourceB || undefined}
              options={drawingLoras.map((item) => ({ label: item.name, value: item.name }))}
              onChange={setMergeSourceB}
            />
          </div>
          <div className="train-field">
            <Tooltip title="源 A 的有效强度比例，默认 1.0。">
              <span className="setting-label">比例 A</span>
            </Tooltip>
            <InputNumber
              min={trainConfig.merge_ratio_min}
              max={trainConfig.merge_ratio_max}
              step={trainConfig.merge_ratio_step}
              value={mergeRatioA}
              onChange={(value) => setMergeRatioA(value ?? trainConfig.merge_ratio_default)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <Tooltip title="源 B 的有效强度比例，默认 1.0。">
              <span className="setting-label">比例 B</span>
            </Tooltip>
            <InputNumber
              min={trainConfig.merge_ratio_min}
              max={trainConfig.merge_ratio_max}
              step={trainConfig.merge_ratio_step}
              value={mergeRatioB}
              onChange={(value) => setMergeRatioB(value ?? trainConfig.merge_ratio_default)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <Tooltip title="合并产物文件名，自动补 .safetensors，写入 ComfyUI LoRA 目录。">
              <span className="setting-label">输出名称</span>
            </Tooltip>
            <Input value={mergeOutputName} onChange={(event) => setMergeOutputName(event.target.value)} placeholder="merged_lora" />
          </div>
          <div className="train-field">
            <Tooltip title="输出文件已存在时是否允许覆盖。">
              <span className="setting-label">覆盖</span>
            </Tooltip>
            <Checkbox checked={mergeOverwrite} onChange={(event) => setMergeOverwrite(event.target.checked)}>
              允许覆盖同名文件
            </Checkbox>
          </div>
        </div>
        <Space style={{ marginTop: 8 }}>
          <Button type="primary" icon={<PlayCircleOutlined />} loading={mergeJob?.status === 'running'} onClick={() => void handleStartMerge()}>
            一键合并
          </Button>
          {mergeJob?.status === 'running' ? <Tag color="blue">合并中…</Tag> : null}
          {mergeJob?.status === 'done' && mergeJob.output_file ? <Tag color="green">已生成 {mergeJob.output_file}</Tag> : null}
          {mergeJob?.status === 'error' ? <Tag color="red">失败：{mergeJob.error}</Tag> : null}
        </Space>
      </Card>

      <Card
        title="LoRA 目录"
        size="small"
        extra={
          <Button size="small" icon={<ReloadOutlined />} loading={lorasLoading} onClick={loadLoras}>
            刷新
          </Button>
        }
      >
        {lorasList.length === 0 ? (
          <div className="train-status-text">暂无 LoRA 文件</div>
        ) : (
          <div className="train-outputs">
            {lorasList.map((item) => (
              <div key={item.name} className="train-output-row">
                <div className="train-output-name">
                  {item.protected ? <Tag color="blue">已保护</Tag> : null}
                  <Tag color={item.usage_count && item.usage_count >= 50 ? 'orange' : 'default'}>
                    使用 {item.usage_count ?? 0} 次
                  </Tag>
                  {item.compatible === false ? (
                    <Tag color="purple" title={item.incompatible_reason || '视频 LoRA'}>
                      视频 LoRA
                    </Tag>
                  ) : null}
                  <span>
                    {item.name}（{item.size_mb}MB）
                  </span>
                </div>
                <Space className="train-output-actions">
                  <Button size="small" onClick={() => void handleToggleProtect(item)}>
                    {item.protected ? '取消保护' : '保护'}
                  </Button>
                  <Popconfirm
                    title={`确认删除 ${item.name}？${item.usage_count ? `（已使用 ${item.usage_count} 次）` : ''}`}
                    onConfirm={() => void handleDeleteLora(item.name)}
                  >
                    <Button size="small" danger disabled={item.protected}>
                      删除
                    </Button>
                  </Popconfirm>
                </Space>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Modal
        title="模型架构无法识别"
        open={unknownArchOpen}
        okText="仍然开始训练"
        cancelText="取消"
        onCancel={() => setUnknownArchOpen(false)}
        onOk={() => {
          setUnknownArchOpen(false);
          unknownArchConfirmRef.current = true;
          void handleStart(true);
        }}
      >
        <Alert type="warning" showIcon message={unknownArchDetail || '模型张量结构不在已知架构里，确认后才会开始训练。'} />
      </Modal>
    </div>
  );
}
