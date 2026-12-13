// 前端入口：挂载 React 应用并配置 antd 中文语言包与主题 token
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import React from 'react';
import ReactDOM from 'react-dom/client';
import 'antd/dist/reset.css';
import './styles.css';
import { loadRuntimeConfig } from './stores/runtimeConfig';
import { syncThemeAttribute, themeStore } from './stores/theme';
import { getAntdTheme } from './theme/tokens';

async function bootstrap() {
  await loadRuntimeConfig();
  syncThemeAttribute();
  const { default: App } = await import('./App');

  // 订阅主题 store，切换时让 ConfigProvider 重新生成 antd token
  function Root() {
    const mode = themeStore.mode;
    return (
      <ConfigProvider locale={zhCN} theme={getAntdTheme(mode)}>
        <App />
      </ConfigProvider>
    );
  }

  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <Root />
    </React.StrictMode>,
  );
}

void bootstrap();
