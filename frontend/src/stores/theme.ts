// 主题模式：studio=画室（暖色调），engine=引擎舱（科技感深色）
import useStore from 'resso';

export type ThemeMode = 'studio' | 'engine';

const STORAGE_KEY = 'rider-studio:theme';

function readStoredMode(): ThemeMode {
  return localStorage.getItem(STORAGE_KEY) === 'engine' ? 'engine' : 'studio';
}

export const themeStore = useStore<{ mode: ThemeMode }>({
  mode: readStoredMode(),
});

// 切换主题：更新 store、写根节点属性并持久化
export function setThemeMode(mode: ThemeMode): void {
  themeStore.mode = mode;
  document.documentElement.dataset.theme = mode;
  localStorage.setItem(STORAGE_KEY, mode);
}

// 首屏在 React 挂载前把已保存的主题同步到根节点
export function syncThemeAttribute(): void {
  document.documentElement.dataset.theme = themeStore.mode;
}
