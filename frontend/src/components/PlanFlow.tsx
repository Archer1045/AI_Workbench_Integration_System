import { useMemo } from 'react'
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  type Edge,
  type Node,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'

export type PlanData = {
  nodes: { id: string; label: string }[]
  edges: { source: string; target: string }[]
}

function StepNode({ data }: { data: { label: string; index: number } }) {
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '8px 14px',
        borderRadius: 10,
        background: '#fff',
        border: '1px solid #d9d9d9',
        boxShadow: '0 2px 6px rgba(0, 0, 0, 0.06)',
        fontSize: 13,
        minWidth: 96,
        maxWidth: 200,
      }}
    >
      <span
        style={{
          width: 18,
          height: 18,
          borderRadius: 9,
          background: '#1677ff',
          color: '#fff',
          fontSize: 11,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexShrink: 0,
        }}
      >
        {data.index}
      </span>
      <span style={{ lineHeight: 1.3 }}>{data.label}</span>
      <Handle type="target" position={Position.Left} style={{ background: '#1677ff' }} />
      <Handle type="source" position={Position.Right} style={{ background: '#1677ff' }} />
    </div>
  )
}

const nodeTypes = { step: StepNode }

/** 规划图：横向排布的步骤卡片，支持缩放/拖拽/自动适配。 */
export default function PlanFlow({ plan }: { plan: PlanData }) {
  const { nodes, edges } = useMemo(() => {
    const n: Node[] = plan.nodes.map((x, i) => ({
      id: x.id,
      type: 'step',
      position: { x: i * 215, y: 0 },
      data: { label: x.label, index: i + 1 },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
    }))
    const e: Edge[] = plan.edges.map((x, i) => ({
      id: `e${i}`,
      source: x.source,
      target: x.target,
      type: 'smoothstep',
    }))
    return { nodes: n, edges: e }
  }, [plan])

  if (!plan.nodes.length) {
    return null
  }

  return (
    <div style={{ height: 360, border: '1px solid #f0f0f0', borderRadius: 10, overflow: 'hidden', background: '#fafafa' }}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.15 }}
        minZoom={0.15}
        maxZoom={1.5}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={16} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
