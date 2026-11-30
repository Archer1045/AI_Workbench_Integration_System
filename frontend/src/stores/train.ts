// LoRA 训练跨页共享状态：数据准备 / 训练 / 对比三个页面共用
// 拆页过程中逐步把 TrainPanel 里的共享状态提升到这里
import useStore from 'resso';
import type { DatasetCheck, ModelSlots, TrainProbeItem, TrainingJob } from '../api';

export type TrainWorkspaceState = {
  // 模型槽位（底模 / 文本编码器 / VAE）
  modelSlots: ModelSlots | null;
  // 数据集统计与标签体检结果
  datasetCheck: DatasetCheck | null;
  // 当前训练任务
  trainingJob: TrainingJob | null;
  // 训练中测试出图
  probeItems: TrainProbeItem[];
  loading: boolean;
};

export const trainStore = useStore<TrainWorkspaceState>({
  modelSlots: null,
  datasetCheck: null,
  trainingJob: null,
  probeItems: [],
  loading: false,
});
