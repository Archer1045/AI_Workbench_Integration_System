// 训练数据页：数据集统计、标签体检、标签替换、批量打标、数据集审查、签名扫描、Danbooru 抓图
// LoRA 合并与产物管理仍在「LoRA 训练」旧页，后续迁移
import { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Image,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Segmented,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tag,
  Tooltip,
  message,
} from 'antd';
import {
  ExperimentOutlined,
  FolderOpenOutlined,
  PlayCircleOutlined,
  SearchOutlined,
  StopOutlined,
} from '@ant-design/icons';
import type { ColumnsType } from 'antd/es/table';
import {
  api,
  type CaptionJob,
  type CrawlImportResult,
  type CrawlPost,
  type DatasetCheck,
  type DatasetReviewJob,
  type DatasetReviewResult,
  type DatasetTagReplaceResult,
  type TagIssue,
  type TagIssueKind,
} from '../../api';
import {
  captionIdempotencyKey,
  clearCaptionIdempotencyKey,
  clearCaptionTask,
  loadCaptionTask,
  saveCaptionTask,
} from '../../captionTaskState';
import { getRuntimeConfig } from '../../stores/runtimeConfig';
import {
  loadTrainState,
  saveTrainState,
  type CaptionLanguage,
  type CaptionMode,
} from '../../stores/trainPersist';

const TAG_KIND_LABELS: Record<string, string> = {
  normalize: '写法不统一',
  alias: '别名',
  spelling: '疑似拼错',
  people_conflict: '人数矛盾',
  encoding: '编码问题',
};

interface SignatureItem {
  filename: string;
  caption_name: string;
  matched: string[];
}

export default function TrainDataPanel() {
  const trainConfig = getRuntimeConfig().train;
  const [initialTrainState] = useState(() => loadTrainState());

  const [check, setCheck] = useState<DatasetCheck | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [checkFixingKey, setCheckFixingKey] = useState<string | null>(null);
  const [tagEditOpen, setTagEditOpen] = useState(false);
  const [tagFrom, setTagFrom] = useState('');
  const [tagTo, setTagTo] = useState('');
  const [tagPreview, setTagPreview] = useState<DatasetTagReplaceResult | null>(null);
  const [tagPreviewing, setTagPreviewing] = useState(false);
  const [tagApplying, setTagApplying] = useState(false);
  const [crawlOpen, setCrawlOpen] = useState(false);
  const [crawlTags, setCrawlTags] = useState('');
  const [crawlLimit, setCrawlLimit] = useState(20);
  const [crawlScore, setCrawlScore] = useState<number | null>(null);
  const [crawlRating, setCrawlRating] = useState('');
  const [crawlPosts, setCrawlPosts] = useState<CrawlPost[]>([]);
  const [crawlSelected, setCrawlSelected] = useState<number[]>([]);
  const [crawlLoading, setCrawlLoading] = useState(false);
  const [crawlImporting, setCrawlImporting] = useState(false);
  const [crawlResult, setCrawlResult] = useState<CrawlImportResult | null>(null);

  const [captionMode, setCaptionMode] = useState<CaptionMode>(initialTrainState.mode);
  const [captionLanguage, setCaptionLanguage] = useState<CaptionLanguage>(initialTrainState.language);
  const [captionSkipExisting, setCaptionSkipExisting] = useState(initialTrainState.skipExisting);
  const [captionThreshold, setCaptionThreshold] = useState(initialTrainState.threshold);
  const [captionBatch, setCaptionBatch] = useState(initialTrainState.captionBatchSize);
  const [removeUnderscore, setRemoveUnderscore] = useState(initialTrainState.removeUnderscore);
  const [captionJobId, setCaptionJobId] = useState(loadCaptionTask);
  const [captionJob, setCaptionJob] = useState<CaptionJob | null>(null);
  const [captionStarting, setCaptionStarting] = useState(false);

  const [reviewJobId, setReviewJobId] = useState('');
  const [reviewJob, setReviewJob] = useState<DatasetReviewJob | null>(null);
  const [reviewFilter, setReviewFilter] = useState<'all' | 'broken'>('all');
  const [selectedReviewFiles, setSelectedReviewFiles] = useState<string[]>([]);
  const [signatureItems, setSignatureItems] = useState<SignatureItem[]>([]);
  const [signatureOpen, setSignatureOpen] = useState(false);
  const [signatureLoading, setSignatureLoading] = useState(false);

  const refresh = async () => {
    setLoading(true);
    setError('');
    try {
      const { data } = await api.get<DatasetCheck>('/train/dataset-check');
      setCheck(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : '体检失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  // 打标参数与旧页共用同一份持久化配置，避免两处表单各存一套
  useEffect(() => {
    saveTrainState({
      ...loadTrainState(),
      mode: captionMode,
      language: captionLanguage,
      skipExisting: captionSkipExisting,
      threshold: captionThreshold,
      captionBatchSize: captionBatch,
      removeUnderscore,
    });
  }, [captionMode, captionLanguage, captionSkipExisting, captionThreshold, captionBatch, removeUnderscore]);

  // 恢复上次打标任务
  useEffect(() => {
    api
      .get<{ item: CaptionJob | null }>('/train/caption/latest')
      .then((res) => {
        if (!res.data.item) {
          clearCaptionTask();
          return;
        }
        setCaptionJobId(res.data.item.job_id);
        setCaptionJob(res.data.item);
        saveCaptionTask(res.data.item.job_id);
        if (res.data.item.status !== 'running') {
          clearCaptionIdempotencyKey();
        }
      })
      .catch(() => undefined);
  }, []);

  // 打标轮询
  useEffect(() => {
    if (!captionJobId) return;
    let timer = 0;
    const tick = () => {
      api
        .get<CaptionJob>(`/train/caption/${captionJobId}`)
        .then((res) => {
          setCaptionJob(res.data);
          if (res.data.status === 'running') {
            timer = window.setTimeout(tick, 2000);
          } else {
            clearCaptionIdempotencyKey();
            void refresh();
          }
        })
        .catch((err: unknown) => {
          const status = (err as { response?: { status?: number } }).response?.status;
          if (status === 404) {
            clearCaptionTask();
            clearCaptionIdempotencyKey();
            setCaptionJobId('');
            setCaptionJob(null);
            return;
          }
          timer = window.setTimeout(tick, 5000);
        });
    };
    tick();
    return () => window.clearTimeout(timer);
  }, [captionJobId]);

  // 数据集审查轮询
  useEffect(() => {
    if (!reviewJobId) return;
    let timer = 0;
    const tick = () => {
      api
        .get<DatasetReviewJob>(`/train/dataset/review/${reviewJobId}`)
        .then((res) => {
          setReviewJob(res.data);
          if (res.data.status === 'running') {
            timer = window.setTimeout(tick, 2000);
          }
        })
        .catch(() => {
          timer = window.setTimeout(tick, 5000);
        });
    };
    tick();
    return () => window.clearTimeout(timer);
  }, [reviewJobId]);

  const handleStartCaption = async () => {
    setCaptionStarting(true);
    try {
      const { data } = await api.post<{ job_id: string; status: string; reused?: boolean }>(
        '/train/caption',
        {
          mode: captionMode,
          skip_existing: captionSkipExisting,
          threshold: captionThreshold,
          batch_size: captionBatch,
          remove_underscore: removeUnderscore,
          language: captionLanguage,
        },
        { headers: { 'Idempotency-Key': captionIdempotencyKey() } },
      );
      setCaptionJobId(data.job_id);
      saveCaptionTask(data.job_id);
      setCaptionJob({
        job_id: data.job_id,
        mode: captionMode,
        status: 'running',
        total: 0,
        done: 0,
        last_file: '',
        log: '',
        error: null,
      });
      if (data.reused) message.info('已恢复正在运行的打标任务');
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '启动失败');
    } finally {
      setCaptionStarting(false);
    }
  };

  const handleStopCaption = async () => {
    if (!captionJobId) return;
    try {
      await api.post(`/train/caption/${captionJobId}/stop`);
    } catch {
      message.error('停止失败');
    }
  };

  const handleStartReview = async () => {
    try {
      const { data } = await api.post<{ job_id: string; status: string }>('/train/dataset/review', {});
      setReviewJobId(data.job_id);
      setReviewJob(null);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '审查启动失败');
    }
  };

  const handleExclude = async (filename: string) => {
    try {
      await api.post('/train/dataset/exclude', { filename });
      message.success(`已移出 ${filename}`);
      setReviewJob((prev) =>
        prev ? { ...prev, results: prev.results.filter((item) => item.filename !== filename) } : prev,
      );
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '移出失败');
    }
  };

  const handleExcludeMany = async (filenames: string[]) => {
    if (filenames.length === 0) return;
    try {
      const { data } = await api.post<{ moved: string[]; skipped: string[] }>('/train/dataset/exclude-many', {
        filenames,
      });
      message.success(`已移出 ${data.moved.length} 张${data.skipped.length ? `，跳过 ${data.skipped.length} 张` : ''}`);
      const removed = new Set(filenames);
      setReviewJob((prev) =>
        prev ? { ...prev, results: prev.results.filter((item) => !removed.has(item.filename)) } : prev,
      );
      setSelectedReviewFiles([]);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '批量移出失败');
    }
  };

  const handleDeleteReview = async (filename: string) => {
    try {
      await api.post('/train/dataset/delete', { filename });
      message.success(`已删除 ${filename}`);
      setReviewJob((prev) =>
        prev ? { ...prev, results: prev.results.filter((item) => item.filename !== filename) } : prev,
      );
      setSelectedReviewFiles((prev) => prev.filter((item) => item !== filename));
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '删除失败');
    }
  };

  const handleSignatureScan = async () => {
    setSignatureLoading(true);
    try {
      const { data } = await api.get<{ items: SignatureItem[] }>('/train/dataset/signature-scan');
      setSignatureItems(data.items || []);
      setSignatureOpen(true);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '签名扫描失败');
    } finally {
      setSignatureLoading(false);
    }
  };

  const handleFixIssue = async (issue: TagIssue) => {
    const key = `${issue.file}|${issue.tag}|${issue.kind}`;
    setCheckFixingKey(key);
    try {
      if (issue.kind === 'encoding') {
        await api.post('/train/dataset/encoding/fix', { filenames: [issue.file] });
      } else {
        await api.post<DatasetTagReplaceResult>('/train/dataset/tags/replace', {
          from_tag: issue.tag,
          to_tag: issue.suggestion,
          filenames: [issue.file],
          dry_run: false,
        });
      }
      message.success('已修复');
      await refresh();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '修复失败');
    } finally {
      setCheckFixingKey(null);
    }
  };

  const handleFixAll = () => {
    if (!check || check.tag_auto_fixable_total === 0) return;
    Modal.confirm({
      title: '批量修复可一键修复的标签？',
      content: `将修复 ${check.tag_auto_fixable_total} 条写法不统一和别名标签，改动前自动备份到 tag_backups。`,
      okText: '开始修复',
      cancelText: '取消',
      onOk: async () => {
        setCheckFixingKey('__all__');
        try {
          const { data } = await api.post<{ affected_files: number; affected_tags: number }>(
            '/train/dataset/tags/fix',
            {},
          );
          message.success(`已修复 ${data.affected_files} 个文件、${data.affected_tags} 个标签`);
          await refresh();
        } catch (e: unknown) {
          const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
          message.error(detail || '批量修复失败');
        } finally {
          setCheckFixingKey(null);
        }
      },
    });
  };

  const handleTagPreview = async () => {
    const from = tagFrom.trim();
    if (!from) {
      message.warning('请先输入原标签');
      return;
    }
    setTagPreviewing(true);
    try {
      const { data } = await api.post<DatasetTagReplaceResult>('/train/dataset/tags/replace', {
        from_tag: from,
        to_tag: tagTo.trim(),
        dry_run: true,
      });
      setTagPreview(data);
      if (data.affected_files === 0) message.info('没有标签文件包含该标签');
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '预览失败');
    } finally {
      setTagPreviewing(false);
    }
  };

  const handleTagApply = async () => {
    if (!tagPreview) return;
    setTagApplying(true);
    try {
      const { data } = await api.post<DatasetTagReplaceResult>('/train/dataset/tags/replace', {
        from_tag: tagFrom.trim(),
        to_tag: tagTo.trim(),
        dry_run: false,
      });
      message.success(
        `已替换 ${data.affected_files} 个文件，共 ${data.affected_tags} 处${data.backup_dir ? `；备份：${data.backup_dir}` : ''}`,
      );
      await refresh();
      setTagEditOpen(false);
      setTagFrom('');
      setTagTo('');
      setTagPreview(null);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '替换失败');
    } finally {
      setTagApplying(false);
    }
  };

  const handleCrawlPreview = async () => {
    const tags = crawlTags.trim();
    if (!tags) {
      message.warning('请先填写 Danbooru 标签');
      return;
    }
    setCrawlLoading(true);
    setCrawlResult(null);
    try {
      const { data } = await api.post<{ task_id: string; count: number; posts: CrawlPost[] }>(
        '/train/crawl/preview',
        {
          tags,
          limit: crawlLimit,
          page: 1,
          score: crawlScore ? String(crawlScore) : '',
          rating: crawlRating,
        },
      );
      setCrawlPosts(data.posts);
      setCrawlSelected(data.posts.map((post) => post.id));
      if (!data.count) message.info('没有匹配的图，换个标签试试');
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '抓图预览失败');
    } finally {
      setCrawlLoading(false);
    }
  };

  const handleCrawlImport = async () => {
    const posts = crawlPosts.filter((post) => crawlSelected.includes(post.id));
    if (!posts.length) {
      message.warning('先勾选要导入的图');
      return;
    }
    setCrawlImporting(true);
    try {
      const { data } = await api.post<CrawlImportResult>('/train/crawl/import', { posts });
      setCrawlResult(data);
      message.success(
        `已导入 ${data.imported.length} 张，跳过 ${data.skipped.length} 张，失败 ${data.failed.length} 张`,
      );
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '导入失败');
    } finally {
      setCrawlImporting(false);
    }
  };

  const tagIssueColumns: ColumnsType<TagIssue> = [
    { title: '文件', dataIndex: 'file', width: 170, ellipsis: true },
    { title: '标签', dataIndex: 'tag', width: 150, ellipsis: true },
    {
      title: '类型',
      dataIndex: 'kind',
      width: 90,
      render: (kind: TagIssueKind) => TAG_KIND_LABELS[kind],
    },
    {
      title: '建议',
      dataIndex: 'suggestion',
      render: (_: string, issue: TagIssue) => {
        if (issue.kind === 'spelling') return `是否想改为：${issue.candidates.join(' / ')}`;
        if (issue.kind === 'people_conflict') return issue.tag;
        return issue.suggestion;
      },
    },
    {
      title: '操作',
      width: 80,
      render: (_: unknown, issue: TagIssue) =>
        issue.auto_fixable ? (
          <Button
            size="small"
            loading={checkFixingKey === `${issue.file}|${issue.tag}|${issue.kind}`}
            onClick={() => void handleFixIssue(issue)}
          >
            修
          </Button>
        ) : (
          <span>需手动</span>
        ),
    },
  ];

  const reviewColumns: ColumnsType<DatasetReviewResult> = [
    {
      title: '缩略图',
      dataIndex: 'filename',
      key: 'thumb',
      width: 72,
      render: (filename: string) => (
        <Image
          src={`/api/train/dataset/image/${encodeURIComponent(filename)}`}
          width={48}
          height={48}
          style={{ objectFit: 'cover', borderRadius: 4 }}
        />
      ),
    },
    { title: '文件名', dataIndex: 'filename', key: 'filename', ellipsis: true },
    {
      title: 'AI 判断问题',
      dataIndex: 'issues',
      key: 'issues',
      render: (issues: string[]) => (issues && issues.length > 0 ? issues.join('；') : '无明显问题'),
    },
    {
      title: '状态',
      dataIndex: 'ok',
      key: 'ok',
      width: 100,
      render: (ok: boolean) => <Tag color={ok ? 'green' : 'red'}>{ok ? '通过' : '明显崩坏'}</Tag>,
    },
    {
      title: '操作',
      key: 'action',
      width: 180,
      render: (_, record) => (
        <Space>
          <Popconfirm title={`确认将 ${record.filename} 移出数据集？`} onConfirm={() => void handleExclude(record.filename)}>
            <Button size="small">移出</Button>
          </Popconfirm>
          <Popconfirm
            title={`确认永久删除 ${record.filename}？`}
            description="会同时删除同名 .txt 标签，不可恢复。"
            onConfirm={() => void handleDeleteReview(record.filename)}
          >
            <Button size="small" danger>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const signatureColumns: ColumnsType<SignatureItem> = [
    {
      title: '缩略图',
      dataIndex: 'filename',
      key: 'thumb',
      width: 72,
      render: (filename: string) => (
        <Image
          src={`/api/train/dataset/image/${encodeURIComponent(filename)}`}
          width={48}
          height={48}
          style={{ objectFit: 'cover', borderRadius: 4 }}
        />
      ),
    },
    {
      title: '文件名',
      dataIndex: 'filename',
      key: 'filename',
      ellipsis: true,
      render: (value: string) => <Tooltip title={value}>{value}</Tooltip>,
    },
    {
      title: '标签文件',
      dataIndex: 'caption_name',
      key: 'caption_name',
      ellipsis: true,
      render: (value: string) => <Tooltip title={value}>{value}</Tooltip>,
    },
    {
      title: '命中关键词',
      dataIndex: 'matched',
      key: 'matched',
      render: (matched: string[]) => (
        <Space size={4} wrap>
          {matched.map((keyword) => (
            <Tag key={keyword} color="orange">
              {keyword}
            </Tag>
          ))}
        </Space>
      ),
    },
  ];

  const captionRunning = captionJob?.status === 'running';
  const captionPercent = captionJob && captionJob.total > 0 ? Math.round((captionJob.done / captionJob.total) * 100) : 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card
        title="训练数据"
        extra={
          <Space>
            <Button onClick={() => void refresh()} loading={loading}>
              刷新体检
            </Button>
            <Button onClick={() => void api.post('/train/open-dataset').catch(() => message.error('打开数据集失败'))}>
              打开数据集
            </Button>
            <Button icon={<ExperimentOutlined />} loading={reviewJob?.status === 'running'} onClick={() => void handleStartReview()}>
              AI 审查
            </Button>
            <Button icon={<SearchOutlined />} loading={signatureLoading} onClick={() => void handleSignatureScan()}>
              签名扫描
            </Button>
            <Button type="primary" ghost onClick={() => setCrawlOpen(true)}>
              Danbooru 抓图
            </Button>
          </Space>
        }
      >
        <Alert
          type="info"
          showIcon
          message="拆页迁移中"
          description="数据集统计、标签体检、标签替换、批量打标、数据集审查、签名扫描、Danbooru 抓图已经搬到这里；LoRA 合并与产物管理仍在「LoRA 训练」页。"
        />
        {error ? <Alert style={{ marginTop: 16 }} type="error" showIcon message={error} /> : null}
        {loading && !check ? <Spin style={{ marginTop: 24 }} /> : null}
        {check ? (
          <Space size={24} wrap style={{ marginTop: 16 }}>
            <Statistic title="图片数" value={check.image_count} />
            <Statistic title="缺失标注" value={check.missing_txt} />
            <Statistic title="低分辨率" value={check.low_res.length} />
            <Statistic title="重复" value={check.duplicates.length} />
            <Statistic title="可疑" value={check.suspicious.length} />
            <Statistic title="标签问题" value={check.tag_issues?.length ?? 0} />
            <Statistic title="可一键修" value={check.tag_auto_fixable_total ?? 0} />
          </Space>
        ) : null}
      </Card>

      <Card title="标签体检" size="small" extra={check && check.tag_auto_fixable_total > 0 ? (
        <Button size="small" type="primary" ghost loading={checkFixingKey === '__all__'} onClick={handleFixAll}>
          全部修复（{check.tag_auto_fixable_total}）
        </Button>
      ) : null}>
        {check?.tag_issue_counts && Object.keys(check.tag_issue_counts).length > 0 ? (
          <Space size={16} wrap style={{ marginBottom: 12 }}>
            {Object.entries(check.tag_issue_counts).map(([kind, count]) => (
              <Tag key={kind} color={count > 0 ? 'orange' : 'green'}>
                {TAG_KIND_LABELS[kind] ?? kind}：{count}
              </Tag>
            ))}
          </Space>
        ) : null}
        {check && (check.tag_issues?.length ?? 0) > 0 ? (
          <Table
            rowKey={(issue) => `${issue.file}|${issue.tag}|${issue.kind}`}
            size="small"
            dataSource={check.tag_issues}
            columns={tagIssueColumns}
            pagination={{ pageSize: 10, showSizeChanger: false }}
          />
        ) : (
          <Alert type="success" showIcon message="没有未处理的标签问题" />
        )}
      </Card>

      <Card title="标签替换" size="small" extra={<Button size="small" onClick={() => setTagEditOpen(true)}>手动替换</Button>}>
        <div className="train-status-text">从旧写法批量替换成新写法，改动前自动备份到 tag_backups。</div>
      </Card>

      <Card title="批量打标" size="small">
        <Space wrap>
          <Tooltip title="打标模型：WD14 标签标准、速度快；qwen2.5vl 可输出英文标签或中文描述。">
            <Segmented
              value={captionMode}
              options={[
                { label: 'WD14（默认）', value: 'wd14' },
                { label: 'qwen2.5vl', value: 'qwen' },
              ]}
              onChange={(value) => setCaptionMode(value as CaptionMode)}
            />
          </Tooltip>
          {captionMode === 'wd14' ? (
            <Space wrap>
              <span>
                阈值{' '}
                <Tooltip title="置信度阈值：只有置信度高于该值的标签才会写入 .txt。调低会得到更多标签但准确率下降，调高则标签更少但更精准。">
                  <span style={{ color: '#6b7280' }}>?</span>
                </Tooltip>
              </span>
              <InputNumber
                min={trainConfig.caption_threshold_min}
                max={trainConfig.caption_threshold_max}
                step={trainConfig.caption_threshold_step}
                value={captionThreshold}
                onChange={(value) => setCaptionThreshold(value ?? trainConfig.default_caption_threshold)}
              />
              <span>Batch</span>
              <InputNumber
                min={trainConfig.caption_batch_min}
                max={trainConfig.caption_batch_max}
                value={captionBatch}
                onChange={(value) => setCaptionBatch(value ?? trainConfig.default_caption_batch_size)}
              />
              <Checkbox checked={removeUnderscore} onChange={(e) => setRemoveUnderscore(e.target.checked)}>
                移除下划线
              </Checkbox>
            </Space>
          ) : (
            <Radio.Group value={captionLanguage} onChange={(e) => setCaptionLanguage(e.target.value)} optionType="button">
              <Radio.Button value="tags">英文标签</Radio.Button>
              <Radio.Button value="description">中文描述</Radio.Button>
            </Radio.Group>
          )}
          <Checkbox checked={captionSkipExisting} onChange={(e) => setCaptionSkipExisting(e.target.checked)}>
            跳过已有标签
          </Checkbox>
          <Button type="primary" icon={<PlayCircleOutlined />} loading={captionStarting} disabled={captionRunning} onClick={() => void handleStartCaption()}>
            开始打标
          </Button>
          <Button danger icon={<StopOutlined />} disabled={!captionRunning} onClick={() => void handleStopCaption()}>
            停止
          </Button>
        </Space>
        {captionJob ? (
          <div style={{ marginTop: 12 }}>
            <Progress
              percent={captionPercent}
              status={captionRunning ? 'active' : captionJob.status === 'error' ? 'exception' : captionJob.status === 'stopped' ? 'normal' : 'success'}
            />
            <div className="train-status-text">
              {captionJob.last_file ||
                (captionRunning
                  ? '处理中...'
                  : captionJob.status === 'done'
                    ? '已完成'
                    : captionJob.status === 'error'
                      ? `失败：${captionJob.error || ''}`
                      : '已停止')}
            </div>
          </div>
        ) : null}
      </Card>

      <Card
        title="数据集审查"
        size="small"
        extra={
          <Space>
            <Tag color="red">问题图 {reviewJob?.results.filter((item) => !item.ok).length ?? 0} 张</Tag>
            <Button size="small" loading={reviewJob?.status === 'running'} onClick={() => void handleStartReview()}>
              开始审查
            </Button>
          </Space>
        }
      >
        {reviewJob && reviewJob.results.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <Space wrap>
              <Segmented
                value={reviewFilter}
                options={[
                  { label: '全部', value: 'all' },
                  { label: '只看问题图', value: 'broken' },
                ]}
                onChange={(value) => setReviewFilter(value as 'all' | 'broken')}
              />
              <Button
                size="small"
                onClick={() =>
                  setSelectedReviewFiles((reviewJob.results || []).filter((item) => !item.ok).map((item) => item.filename))
                }
              >
                全选问题图
              </Button>
              <Popconfirm
                title={`确认将选中的 ${selectedReviewFiles.length} 张图片移出数据集？`}
                onConfirm={() => void handleExcludeMany(selectedReviewFiles)}
              >
                <Button size="small" type="primary" disabled={selectedReviewFiles.length === 0}>
                  批量移出
                </Button>
              </Popconfirm>
              <Tag>已选 {selectedReviewFiles.length} 张</Tag>
            </Space>
            <Table
              rowKey="filename"
              size="small"
              columns={reviewColumns}
              dataSource={reviewFilter === 'broken' ? reviewJob.results.filter((item) => !item.ok) : reviewJob.results}
              pagination={{ pageSize: 10, showSizeChanger: false }}
              rowSelection={{
                selectedRowKeys: selectedReviewFiles,
                onChange: (keys) => setSelectedReviewFiles(keys.map(String)),
              }}
            />
          </div>
        ) : reviewJob?.status === 'running' ? (
          <div className="train-status-text">审查中 {reviewJob.done}/{reviewJob.total}…</div>
        ) : (
          <div className="train-status-text">用视觉模型逐张检查数据集，标出明显崩坏的图。审查前会先备份标注文件。</div>
        )}
      </Card>

      <Modal title="标签替换" open={tagEditOpen} onCancel={() => setTagEditOpen(false)} footer={
        <Space>
          <Button onClick={() => setTagEditOpen(false)}>取消</Button>
          <Button loading={tagPreviewing} onClick={() => void handleTagPreview()}>预览</Button>
          <Button type="primary" loading={tagApplying} disabled={!tagPreview} onClick={() => void handleTagApply()}>应用</Button>
        </Space>
      } width={520}>
        <Space direction="vertical" style={{ width: '100%' }}>
          <Input placeholder="原标签，例如 long hair" value={tagFrom} onChange={(event) => setTagFrom(event.target.value)} />
          <Input placeholder="替换为，例如 long_hair" value={tagTo} onChange={(event) => setTagTo(event.target.value)} />
          {tagPreview ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <Tag>涉及文件 {tagPreview.affected_files}</Tag>
              <Tag>涉及标签 {tagPreview.affected_tags}</Tag>
              <Tag color="blue">备份 {tagPreview.backup_dir || '（预览不备份）'}</Tag>
            </div>
          ) : null}
        </Space>
      </Modal>

      <Modal title="签名扫描结果" open={signatureOpen} footer={<Button onClick={() => setSignatureOpen(false)}>关闭</Button>} width={860} onCancel={() => setSignatureOpen(false)}>
        <Tag color={signatureItems.length > 0 ? 'orange' : 'green'}>命中 {signatureItems.length} 个文件</Tag>
        {signatureItems.length > 0 ? (
          <Table rowKey="filename" size="small" columns={signatureColumns} dataSource={signatureItems} pagination={{ pageSize: 10, showSizeChanger: false }} />
        ) : (
          <div style={{ marginTop: 12, color: '#6b7280' }}>未发现疑似签名、水印或文字 Logo 的标签</div>
        )}
      </Modal>

      <Modal title="从 Danbooru 抓取训练图" open={crawlOpen} footer={null} width={920} destroyOnClose onCancel={() => setCrawlOpen(false)}>
        <Space wrap style={{ marginBottom: 12 }}>
          <Input placeholder="标签，例如 luna_(honkai_impact) solo" value={crawlTags} onChange={(event) => setCrawlTags(event.target.value)} style={{ width: 340 }} />
          <InputNumber min={1} max={50} value={crawlLimit} onChange={(value) => setCrawlLimit(value ?? 20)} addonBefore="数量" />
          <InputNumber min={0} max={10000} value={crawlScore} onChange={(value) => setCrawlScore(value)} addonBefore="分数≥" style={{ width: 150 }} />
          <Select
            value={crawlRating}
            onChange={setCrawlRating}
            options={[
              { label: '不限分级', value: '' },
              { label: 'general', value: 'g' },
              { label: 'sensitive', value: 's' },
              { label: 'explicit', value: 'e' },
            ]}
            style={{ width: 130 }}
          />
          <Button type="primary" loading={crawlLoading} onClick={() => void handleCrawlPreview()}>
            预览
          </Button>
        </Space>
        {crawlPosts.length ? (
          <>
            <div style={{ marginBottom: 8 }}>
              共 {crawlPosts.length} 张，已选 {crawlSelected.length} 张
              <Button size="small" type="link" onClick={() => setCrawlSelected(crawlPosts.map((post) => post.id))}>
                全选
              </Button>
              <Button size="small" type="link" onClick={() => setCrawlSelected([])}>
                清空
              </Button>
            </div>
            <Checkbox.Group value={crawlSelected} onChange={(values) => setCrawlSelected(values as number[])} style={{ width: '100%' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 12, maxHeight: 420, overflowY: 'auto' }}>
                {crawlPosts.map((post) => (
                  <div key={post.id} style={{ border: '1px solid var(--w-border)', borderRadius: 8, padding: 6 }}>
                    <Checkbox value={post.id}>
                      <Image src={post.preview_url} alt={`post ${post.id}`} style={{ width: '100%', height: 150, objectFit: 'cover' }} />
                    </Checkbox>
                    <div style={{ fontSize: 12, color: '#6b7280', marginTop: 4 }}>
                      #{post.id} · 分数 {post.score ?? 0}
                    </div>
                  </div>
                ))}
              </div>
            </Checkbox.Group>
            <Button type="primary" style={{ marginTop: 12 }} loading={crawlImporting} onClick={() => void handleCrawlImport()}>
              导入选中（{crawlSelected.length} 张）
            </Button>
          </>
        ) : null}
        {crawlResult ? (
          <div style={{ marginTop: 12, fontSize: 13 }}>
            <Tag color="green">导入 {crawlResult.imported.length}</Tag>
            <Tag>跳过 {crawlResult.skipped.length}</Tag>
            <Tag color={crawlResult.failed.length ? 'red' : 'default'}>失败 {crawlResult.failed.length}</Tag>
            {crawlResult.failed.length ? (
              <div style={{ marginTop: 6, color: '#b91c1c' }}>
                {crawlResult.failed.slice(0, 5).map((item) => `#${item.id} ${item.reason}`).join('；')}
              </div>
            ) : null}
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
