// 工作台当前激活的 Tab
import useStore from 'resso';

export type TabKey =
  | 'agent'
  | 'draw'
  | 'gameAssistant'
  | 'akAssistant'
  | 'fgoAssistant'
  | 'hsrAssistant'
  | 'agentAssistant'
  | 'azurAssistant'
  | 'mcAssistant'
  | 'prompt'
  | 'presetLibrary'
  | 'presetAssets'
  | 'records'
  | 'trainData'
  | 'trainRun'
  | 'trainCompare'
  | 'companion'
  | 'settings'
  | 'video';

export const uiStore = useStore<{ activeTab: TabKey }>({
  activeTab: 'draw',
});
