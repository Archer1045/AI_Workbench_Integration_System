// 单行省略文本，悬停显示全文，对比结果里复用
import { Tooltip } from 'antd';

export default function CompareEllipsis({ text, color }: { text: string; color?: string }) {
  return (
    <Tooltip title={text}>
      <span
        style={{
          display: 'block',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
          fontSize: 12,
          color: color || '#374151',
        }}
      >
        {text}
      </span>
    </Tooltip>
  );
}
