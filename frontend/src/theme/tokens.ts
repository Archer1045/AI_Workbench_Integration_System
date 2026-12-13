// 两套 antd 主题 token：studio=画室（暖色），engine=引擎舱（深色科技感）
import { theme as antdTheme, type ThemeConfig } from 'antd';
import type { ThemeMode } from '../stores/theme';

export const THEME_OPTIONS: { label: string; value: ThemeMode }[] = [
  { label: '画室', value: 'studio' },
  { label: '引擎舱', value: 'engine' },
];

const studioTheme: ThemeConfig = {
  token: {
    colorPrimary: '#b25e36',
    colorInfo: '#b25e36',
    colorSuccess: '#6e7a4b',
    colorWarning: '#c08a34',
    colorError: '#a85a55',
    colorBgLayout: '#f6eedd',
    colorBorder: '#e2d3b8',
    colorBorderSecondary: '#ece0c8',
    colorText: '#3a2c1e',
    colorTextSecondary: '#6f5a43',
    colorTextTertiary: '#a08c6f',
    borderRadius: 8,
    borderRadiusLG: 10,
    borderRadiusSM: 6,
    fontSize: 14,
    controlHeight: 34,
  },
};

const engineTheme: ThemeConfig = {
  algorithm: antdTheme.darkAlgorithm,
  token: {
    colorPrimary: '#5eead4',
    colorInfo: '#38bdf8',
    colorSuccess: '#5eead4',
    colorWarning: '#f5b043',
    colorError: '#f87171',
    colorBgLayout: '#060c15',
    colorBgContainer: '#0a1624',
    colorBgElevated: '#0d1a2a',
    colorBorder: '#1b3348',
    colorBorderSecondary: '#12283c',
    colorText: '#e8eef6',
    colorTextSecondary: '#8aa0b8',
    colorTextTertiary: '#5d7289',
    borderRadius: 4,
    borderRadiusLG: 6,
    borderRadiusSM: 3,
    fontSize: 14,
    controlHeight: 34,
  },
};

export function getAntdTheme(mode: ThemeMode): ThemeConfig {
  return mode === 'engine' ? engineTheme : studioTheme;
}
