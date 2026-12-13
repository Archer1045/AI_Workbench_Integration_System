// 对比页：训练中出图（probes）、训练后一键对比、收藏
// 对比表单与结果预览从 TrainPanel 的对比弹窗迁移而来，产物收藏列表后续搬入
import { LeftOutlined, RightOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Checkbox, Collapse, Image, Input, InputNumber, message, Popconfirm, Select, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { api, type CompareJob, type LoraItem, type TrainProbes, type TrainingJob } from '../../api';
import { drawStore } from '../../stores/draw';
import { getRuntimeConfig } from '../../stores/runtimeConfig';
import { loadTrainCompareState, saveTrainCompareState, type TrainComparePersistState } from '../../stores/trainPersist';
import { addRecentCompareCombo, buildTrainingOutputGroups } from '../../trainOutputTools';
import CompareEllipsis from './CompareEllipsis';
import {
  clearCompareLast,
  clearCompareTask,
  loadCompareLast,
  loadCompareTask,
  loadStoredStringMatrix,
  RECENT_COMPARE_COMBOS_KEY,
  saveCompareLast,
  saveCompareTask,
  saveStoredValue,
} from './compareStorage';

export default function TrainComparePanel() {
  const compareConfig = getRuntimeConfig().compare;
  const drawConfig = getRuntimeConfig().draw;
  const [initialCompareState] = useState<TrainComparePersistState | null>(loadTrainCompareState);

  const [lorasList, setLorasList] = useState<LoraItem[]>([]);
  const [comparePrompt, setComparePrompt] = useState(
    initialCompareState?.prompt || drawStore.groups.find((group) => group.prompt.trim())?.prompt || '',
  );
  const [compareNegative, setCompareNegative] = useState(
    initialCompareState?.negativePrompt ?? drawStore.negativePrompt,
  );
  const [compareWidth, setCompareWidth] = useState(
    initialCompareState?.width ?? compareConfig.default_width,
  );
  const [compareHeight, setCompareHeight] = useState(
    initialCompareState?.height ?? compareConfig.default_height,
  );
  const [compareSteps, setCompareSteps] = useState(
    initialCompareState?.steps ?? compareConfig.default_steps,
  );
  const [compareCfg, setCompareCfg] = useState(initialCompareState?.cfg ?? compareConfig.default_cfg);
  const [compareSeed, setCompareSeed] = useState(initialCompareState?.seedText || '');
  const [compareLoras, setCompareLoras] = useState<string[]>(initialCompareState?.loras ?? []);
  const [compareComboLoras, setCompareComboLoras] = useState<string[]>(
    initialCompareState?.comboLoras ?? [],
  );
  const [compareComboStrengths, setCompareComboStrengths] = useState<
    Record<string, { model: number; clip: number }>
  >(initialCompareState?.comboStrengths ?? {});
  const [skipTurboDuplicate, setSkipTurboDuplicate] = useState(
    initialCompareState?.skipTurboDuplicate ?? true,
  );
  const [compareJob, setCompareJob] = useState<CompareJob | null>(null);
  const [compareStarting, setCompareStarting] = useState(false);
  const [compareElapsed, setCompareElapsed] = useState(0);
  const [comparePreviewIndex, setComparePreviewIndex] = useState(0);
  const [compareSearch, setCompareSearch] = useState('');
  const [expandedCompareFamilies, setExpandedCompareFamilies] = useState<string[]>([]);
  const [recentCompareCombos, setRecentCompareCombos] = useState<string[][]>(() =>
    loadStoredStringMatrix(RECENT_COMPARE_COMBOS_KEY),
  );

  const [job, setJob] = useState<TrainingJob | null>(null);
  const [probes, setProbes] = useState<TrainProbes | null>(null);

  const drawingLoras = lorasList.filter((item) => item.compatible !== false);
  const compareGroups = buildTrainingOutputGroups(drawingLoras, {
    search: compareSearch,
    kind: 'all',
    favorites: [],
  });
  const effectiveCompareFamilies = compareSearch.trim()
    ? compareGroups.map((group) => group.key)
    : expandedCompareFamilies;

  // LoRA 列表
  useEffect(() => {
    api
      .get<{ loras: LoraItem[] }>('/loras')
      .then((res) => {
        const list = res.data.loras || [];
        setLorasList(list);
        setCompareLoras((current) =>
          current.filter((name) => list.some((item) => item.name === name)),
        );
      })
      .catch(() => setLorasList([]));
  }, []);

  // 对比表单持久化
  useEffect(() => {
    saveTrainCompareState({
      prompt: comparePrompt,
      negativePrompt: compareNegative,
      width: compareWidth,
      height: compareHeight,
      steps: compareSteps,
      cfg: compareCfg,
      seedText: compareSeed,
      loras: compareLoras,
      comboLoras: compareComboLoras,
      comboStrengths: compareComboStrengths,
      skipTurboDuplicate,
    });
  }, [
    comparePrompt,
    compareNegative,
    compareWidth,
    compareHeight,
    compareSteps,
    compareCfg,
    compareSeed,
    compareLoras,
    compareComboLoras,
    compareComboStrengths,
    skipTurboDuplicate,
  ]);

  // 恢复未完成的对比任务 / 上次结果
  useEffect(() => {
    const savedId = loadCompareTask();
    const last = loadCompareLast();
    if (!savedId) {
      if (last && last.results && last.results.length > 0) {
        setCompareJob(last);
      }
      return undefined;
    }
    let cancelled = false;
    api
      .get<CompareJob>(`/train/compare/${savedId}`)
      .then((res) => {
        if (cancelled) return;
        if (res.data.status === 'running') {
          setCompareJob({ ...res.data, results: res.data.results || [] });
          const poll = async () => {
            while (true) {
              await new Promise((resolve) => setTimeout(resolve, 2000));
              try {
                const next = await api.get<CompareJob>(`/train/compare/${savedId}`);
                if (cancelled) return;
                setCompareJob(next.data);
                if (next.data.status !== 'running') {
                  saveCompareLast(next.data);
                  clearCompareTask();
                  return;
                }
              } catch {
                return;
              }
            }
          };
          void poll();
        } else {
          saveCompareLast(res.data);
          clearCompareTask();
        }
      })
      .catch(() => clearCompareTask());
    return () => {
      cancelled = true;
    };
  }, []);

  // 对比用时计时器
  useEffect(() => {
    if (compareJob?.status !== 'running') {
      setCompareElapsed(0);
      return undefined;
    }
    setCompareElapsed(0);
    const timer = window.setInterval(() => setCompareElapsed((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [compareJob?.status]);

  // 训练中测试数据
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const jobRes = await api.get<TrainingJob>('/train/training');
        if (cancelled) {
          return;
        }
        setJob(jobRes.data);
        if (jobRes.data?.job_id && jobRes.data.probe?.enabled) {
          const probeRes = await api.get<TrainProbes>(`/train/probes/${jobRes.data.job_id}`);
          if (!cancelled) {
            setProbes(probeRes.data);
          }
        } else if (!cancelled) {
          setProbes(null);
        }
      } catch {
        // 对比页允许静默失败，下一次轮询继续尝试
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  const toggleCompareLora = (name: string, checked: boolean) => {
    setCompareLoras((current) =>
      checked
        ? current.includes(name)
          ? current
          : [...current, name]
        : current.filter((item) => item !== name),
    );
  };

  const loadRecentCompare = (combo: string[]) => {
    const available = new Set(drawingLoras.map((item) => item.name));
    const next = combo.filter((name) => available.has(name));
    if (next.length === 0) {
      message.warning('这组最近搭配里的 LoRA 当前不可用');
      return;
    }
    setCompareLoras(next);
  };

  const handleStartCompare = async () => {
    if (!comparePrompt.trim()) {
      message.warning('请填写测试提示词');
      return;
    }
    if (compareLoras.length === 0) {
      message.warning('请选择要对比的 LoRA');
      return;
    }
    setRecentCompareCombos((current) => addRecentCompareCombo(current, compareLoras));
    setCompareStarting(true);
    setComparePreviewIndex(0);
    setCompareJob({ job_id: '', status: 'running', total: compareLoras.length, done: 0, results: [] });
    try {
      const { data } = await api.post<CompareJob>('/train/compare-generate', {
        prompt: comparePrompt,
        negative_prompt: compareNegative,
        width: compareWidth,
        height: compareHeight,
        steps: compareSteps,
        cfg: compareCfg,
        seed: compareSeed ? Number(compareSeed) : undefined,
        loras: compareLoras,
        combo_loras: compareComboLoras,
        combo_strengths: compareComboStrengths,
        skip_turbo_duplicate: skipTurboDuplicate,
      });
      setCompareJob({ ...data, status: 'running', total: compareLoras.length, done: 0, results: [] });
      clearCompareLast();
      saveCompareTask(data.job_id);
      const poll = async (jobId: string) => {
        while (true) {
          await new Promise((resolve) => setTimeout(resolve, 2000));
          const res = await api.get<CompareJob>(`/train/compare/${jobId}`);
          setCompareJob(res.data);
          if (res.data.status !== 'running') {
            saveCompareLast(res.data);
            clearCompareTask();
            break;
          }
        }
      };
      void poll(data.job_id);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      message.error(detail || '对比出图启动失败');
      setCompareJob(null);
    } finally {
      setCompareStarting(false);
    }
  };

  const handleStopCompare = async () => {
    if (!compareJob?.job_id) return;
    try {
      await api.post(`/train/compare/${compareJob.job_id}/stop`);
    } catch {
      message.error('停止失败');
    }
  };

  const probeItems = probes?.items ?? [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="panel-box">
        <div className="train-section-title">
          训练中测试
          {job ? <Tag color={job.status === 'running' ? 'blue' : 'default'} style={{ marginLeft: 8 }}>{job.status}</Tag> : null}
        </div>
        <div className="train-status-text">
          每到一个检查点，训练进程会先暂停、用当前权重出图，再接着训练。
        </div>
        <Space size={8} wrap>
          <span className="setting-label">
            任务：{job?.output_name || '无'} · 已出图 {probeItems.length} 张
            {probes?.probing_step ? ` · 正在生成第 ${probes.probing_step} 步` : ''}
          </span>
        </Space>
        <div style={{ marginTop: 12 }}>
          {probeItems.length > 0 ? (
            <Image.PreviewGroup>
              <Space size={16} wrap>
                {probeItems.map((item) => (
                  <div key={item.step} style={{ textAlign: 'center' }}>
                    <Image
                      src={item.image_url}
                      width={180}
                      height={320}
                      style={{ objectFit: 'cover', borderRadius: 8 }}
                    />
                    <div>
                      <Tag color="blue">第 {item.step} 步</Tag>
                    </div>
                  </div>
                ))}
              </Space>
            </Image.PreviewGroup>
          ) : (
            <div className="train-status-text">这个任务没有训练中测试图</div>
          )}
        </div>
      </div>

      <div className="panel-box">
        <div className="train-section-title">一键对比出图</div>
        <div className="train-status-text">用同一提示词和种子分别套不同 LoRA，横向看出图差异。</div>
        <div className="train-config">
          <div className="train-field setting-wide">
            <span className="setting-label">测试提示词</span>
            <Input.TextArea rows={3} value={comparePrompt} onChange={(e) => setComparePrompt(e.target.value)} />
          </div>
          <div className="train-field setting-wide">
            <span className="setting-label">负面提示词</span>
            <Input.TextArea rows={2} value={compareNegative} onChange={(e) => setCompareNegative(e.target.value)} />
          </div>
          <div className="train-field">
            <span className="setting-label">宽</span>
            <InputNumber
              min={compareConfig.width_min}
              max={compareConfig.width_max}
              value={compareWidth}
              onChange={(value) => setCompareWidth(value ?? compareConfig.default_width)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <span className="setting-label">高</span>
            <InputNumber
              min={compareConfig.height_min}
              max={compareConfig.height_max}
              value={compareHeight}
              onChange={(value) => setCompareHeight(value ?? compareConfig.default_height)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <span className="setting-label">步数</span>
            <InputNumber
              min={compareConfig.steps_min}
              max={compareConfig.steps_max}
              value={compareSteps}
              onChange={(value) => setCompareSteps(value ?? compareConfig.default_steps)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <span className="setting-label">CFG</span>
            <InputNumber
              min={compareConfig.cfg_min}
              max={compareConfig.cfg_max}
              step={compareConfig.cfg_step}
              value={compareCfg}
              onChange={(value) => setCompareCfg(value ?? compareConfig.default_cfg)}
              style={{ width: '100%' }}
            />
          </div>
          <div className="train-field">
            <span className="setting-label">Seed</span>
            <Input value={compareSeed} onChange={(e) => setCompareSeed(e.target.value)} placeholder="留空随机" />
          </div>
        </div>

        <div className="train-compare-heading">
          <div className="train-compare-heading-title">
            <span className="setting-label">选择对比 LoRA</span>
            <Tag color="blue">已选 {compareLoras.length}</Tag>
          </div>
          <Space size={6} wrap>
            <Input
              allowClear
              className="train-compare-search"
              prefix={<SearchOutlined />}
              placeholder="搜索名称或族"
              aria-label="搜索对比 LoRA"
              value={compareSearch}
              onChange={(event) => setCompareSearch(event.target.value)}
            />
            <Button
              size="small"
              disabled={compareLoras.length === 0 && compareComboLoras.length === 0}
              onClick={() => {
                setCompareLoras([]);
                setCompareComboLoras([]);
                setCompareComboStrengths({});
              }}
            >
              清空选择
            </Button>
          </Space>
        </div>

        {compareLoras.length > 0 ? (
          <div className="train-compare-selected" aria-label="已选对比 LoRA">
            {compareLoras.map((name) => (
              <Tag
                key={`selected-${name}`}
                color="blue"
                closable
                onClose={(event) => {
                  event.preventDefault();
                  toggleCompareLora(name, false);
                }}
              >
                {name}
              </Tag>
            ))}
          </div>
        ) : null}

        {recentCompareCombos.length > 0 ? (
          <div className="train-compare-recent">
            <span className="setting-label">最近组合</span>
            {recentCompareCombos.map((combo, index) => (
              <Button key={`recent-${index}-${combo.join('|')}`} size="small" onClick={() => loadRecentCompare(combo)}>
                组合 {index + 1} · {combo.length} 个
              </Button>
            ))}
          </div>
        ) : null}

        {compareGroups.length === 0 ? (
          <div className="train-status-text">没有符合条件的 LoRA</div>
        ) : (
          <Collapse
            ghost
            className="train-compare-groups"
            activeKey={effectiveCompareFamilies}
            onChange={(keys) => setExpandedCompareFamilies(Array.isArray(keys) ? keys : [keys])}
            items={compareGroups.map((group) => {
              const selectedInGroup = group.items.filter((item) => compareLoras.includes(item.name)).length;
              return {
                key: group.key,
                label: (
                  <div className="train-output-family-title">
                    <strong>{group.label}</strong>
                    <Space size={4} wrap>
                      <Tag>{group.items.length} 个</Tag>
                      {selectedInGroup > 0 ? <Tag color="blue">已选 {selectedInGroup}</Tag> : null}
                    </Space>
                  </div>
                ),
                children: (
                  <div className="train-compare-options">
                    {group.items.map((item) => (
                      <Checkbox
                        key={item.name}
                        aria-label={`对比 ${item.name}`}
                        checked={compareLoras.includes(item.name)}
                        onChange={(event) => toggleCompareLora(item.name, event.target.checked)}
                      >
                        <span className="train-compare-option-label">{item.name}</span>
                      </Checkbox>
                    ))}
                  </div>
                ),
              };
            })}
          />
        )}

        <div className="setting-label" style={{ marginTop: 10 }}>
          固定搭配 LoRA（每个对比结果额外叠加，不占对比产物数量）
        </div>
        <Select
          mode="multiple"
          allowClear
          showSearch
          optionFilterProp="label"
          className="train-compare-combo-select"
          placeholder="搜索并选择固定搭配 LoRA"
          maxTagCount="responsive"
          value={compareComboLoras}
          options={drawingLoras.map((item) => ({ label: item.name, value: item.name }))}
          onChange={(next) => {
            setCompareComboLoras(next);
            setCompareComboStrengths((current) => {
              const updated = { ...current };
              for (const name of next) {
                updated[name] ||= {
                  model: drawConfig.default_lora_strength_model,
                  clip: drawConfig.default_lora_strength_clip,
                };
              }
              return updated;
            });
          }}
        />
        {compareComboLoras.map((name) => (
          <div key={`strength-${name}`} className="train-output-row" style={{ marginTop: 6 }}>
            <span className="train-output-name" style={{ minWidth: 0 }}>
              {name}
            </span>
            <Space className="train-output-actions">
              <span>模型</span>
              <InputNumber
                min={drawConfig.lora_strength_min}
                max={drawConfig.lora_strength_max}
                step={drawConfig.lora_strength_step}
                value={compareComboStrengths[name]?.model ?? drawConfig.default_lora_strength_model}
                onChange={(value) =>
                  setCompareComboStrengths({
                    ...compareComboStrengths,
                    [name]: {
                      model: value ?? drawConfig.default_lora_strength_model,
                      clip: compareComboStrengths[name]?.clip ?? drawConfig.default_lora_strength_clip,
                    },
                  })
                }
              />
              <span>CLIP</span>
              <InputNumber
                min={drawConfig.lora_strength_min}
                max={drawConfig.lora_strength_max}
                step={drawConfig.lora_strength_step}
                value={compareComboStrengths[name]?.clip ?? drawConfig.default_lora_strength_clip}
                onChange={(value) =>
                  setCompareComboStrengths({
                    ...compareComboStrengths,
                    [name]: {
                      model: compareComboStrengths[name]?.model ?? drawConfig.default_lora_strength_model,
                      clip: value ?? drawConfig.default_lora_strength_clip,
                    },
                  })
                }
              />
            </Space>
          </div>
        ))}
        <Checkbox
          checked={skipTurboDuplicate}
          onChange={(e) => setSkipTurboDuplicate(e.target.checked)}
          style={{ marginTop: 6 }}
        >
          自动跳过含 turbo 的重复搭配
        </Checkbox>
        <div className="train-actions" style={{ marginTop: 8 }}>
          <Button
            type="primary"
            loading={compareStarting || compareJob?.status === 'running'}
            onClick={() => void handleStartCompare()}
          >
            开始对比
          </Button>
          {compareJob?.status === 'running' ? (
            <Button danger onClick={() => void handleStopCompare()}>
              停止
            </Button>
          ) : null}
          {compareJob && compareJob.status !== 'running' && compareJob.results.length > 0 ? (
            <Popconfirm
              title="确认清空上次对比结果？"
              onConfirm={() => {
                clearCompareLast();
                setCompareJob(null);
                setComparePreviewIndex(0);
              }}
            >
              <Button danger>清空结果</Button>
            </Popconfirm>
          ) : null}
          {compareJob ? (
            <Tag color={compareJob.status === 'running' ? 'blue' : compareJob.status === 'done' ? 'green' : 'red'}>
              进度 {compareJob.done}/{compareJob.total} · 用时 {compareElapsed}s
            </Tag>
          ) : null}
        </div>

        {compareJob && compareJob.results && compareJob.results.length > 0 ? (
          <>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 10 }}>
              <Button
                icon={<LeftOutlined />}
                disabled={comparePreviewIndex <= 0}
                onClick={() => setComparePreviewIndex((value) => Math.max(0, value - 1))}
              />
              <div
                style={{
                  flex: 1,
                  minWidth: 0,
                  background: 'var(--w-surface-muted)',
                  borderRadius: 8,
                  padding: 8,
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 4,
                }}
              >
                {compareJob.results[comparePreviewIndex]?.image_url ? (
                  <Image
                    src={compareJob.results[comparePreviewIndex].image_url}
                    style={{ maxWidth: '100%', maxHeight: 320, objectFit: 'contain' }}
                  />
                ) : (
                  <div className="preview-empty">暂无预览</div>
                )}
                {compareJob.results[comparePreviewIndex] ? (
                  <CompareEllipsis text={compareJob.results[comparePreviewIndex].name} />
                ) : null}
                {compareJob.results[comparePreviewIndex]?.combo &&
                compareJob.results[comparePreviewIndex].combo.length > 0 ? (
                  <CompareEllipsis
                    text={`搭配：${compareJob.results[comparePreviewIndex].combo.join(' + ')}`}
                    color="#2563eb"
                  />
                ) : null}
                {compareJob.results[comparePreviewIndex]?.seed ? (
                  <CompareEllipsis text={`seed ${compareJob.results[comparePreviewIndex].seed}`} />
                ) : null}
              </div>
              <Button
                icon={<RightOutlined />}
                disabled={comparePreviewIndex >= compareJob.results.length - 1}
                onClick={() =>
                  setComparePreviewIndex((value) => Math.min(compareJob.results.length - 1, value + 1))
                }
              />
            </div>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))',
                gap: 10,
                marginTop: 10,
              }}
            >
              {compareJob.results.map((item, index) => (
                <div
                  key={`${item.name}-${index}`}
                  className="group-card compare-result-card"
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                    borderColor: index === comparePreviewIndex ? '#2563eb' : undefined,
                  }}
                >
                  <CompareEllipsis text={item.name} />
                  {item.combo && item.combo.length > 0 ? (
                    <CompareEllipsis text={`搭配：${item.combo.join(' + ')}`} color="#2563eb" />
                  ) : null}
                  {item.error ? (
                    <CompareEllipsis text={item.error} color="#dc2626" />
                  ) : item.image_url ? (
                    <div style={{ cursor: 'pointer' }} onClick={() => setComparePreviewIndex(index)}>
                      <Image src={item.image_url} width="100%" style={{ borderRadius: 6 }} preview={false} />
                    </div>
                  ) : null}
                  {item.seed ? <CompareEllipsis text={`seed ${item.seed}`} /> : null}
                </div>
              ))}
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}
