import React from "react";

export interface NodeBottomStackItem {
  key: string;
  /** Lower order renders closer to the node. Reserve ranges for future layers. */
  order: number;
  content: React.ReactNode;
}

export interface NodeBottomStackProps {
  nodeId: string;
  /** Node top-left in React Flow canvas coordinates. */
  x: number;
  y: number;
  /** Node size in canvas coordinates (stack matches node width and scales with viewport). */
  width: number;
  height: number;
  items: NodeBottomStackItem[];
  gap?: number;
  /** "bottom" (default) mounts below the node; "top" mounts above (used when flipY flips top ports downward). */
  placement?: "bottom" | "top";
  /** Dim stack in lockstep with parent node when focus highlighting an unrelated node. */
  dimmed?: boolean;
}

/**
 * 通用节点底部堆叠容器：
 * - 位于 React Flow viewport 坐标系内，随节点移动/画布缩放一起变化；
 * - 所有节点底部浮层（运行状态/Token 徽章、固定输出窗、以后新增的层）统一按 order 从上到下自然堆叠，
 *   不需要每个弹窗单独计算偏移量；
 * - 屏幕坐标弹窗（如人工审批）可通过 getNodeBottomStackRect 读取整体堆叠底部再定位。
 */
export const NODE_BOTTOM_ORDER = {
  STATUS: 10,
  DECORATIONS: 15,
  PINNED_OUTPUT: 20,
  // 预留：30 ~ 90 可用于后续节点级浮层/提示
} as const;

export const NodeBottomStack: React.FC<NodeBottomStackProps> = ({
  nodeId,
  x,
  y,
  width,
  height,
  items,
  gap = 4,
  placement = "bottom",
  dimmed = false,
}) => {
  const ordered = items
    .filter((it) => it.content !== null && it.content !== undefined)
    .slice()
    .sort((a, b) => a.order - b.order);
  if (ordered.length === 0) return null;
  const isTop = placement === "top";
  const orderedList = isTop ? ordered.slice().reverse() : ordered;
  return (
    <div
      data-node-bottom-stack={nodeId}
      data-placement={placement}
      style={{
        position: "absolute",
        transform: isTop
          ? `translate(${x}px, ${y - 8}px) translateY(-100%)`
          : `translate(${x}px, ${y + height + 8}px)`,
        width: `${width}px`,
        pointerEvents: dimmed ? "none" : "all",
        opacity: dimmed ? 0.22 : 1,
        transition: "opacity 160ms ease",
      }}
      className="nodrag nopan z-10 flex flex-col items-center"
    >
      {orderedList.map((it, idx) => (
        <div
          key={it.key}
          data-stack-order={it.order}
          style={{ marginTop: idx === 0 ? 0 : gap }}
          className="w-full flex justify-center"
        >
          {it.content}
        </div>
      ))}
    </div>
  );
};

/** 查询某节点底部堆叠层在屏幕上的整体矩形（供屏幕坐标弹窗定位避让）。 */
export function getNodeBottomStackRect(
  container: ParentNode | null | undefined,
  nodeId: string
): DOMRect | null {
  if (!container || !nodeId) return null;
  const el = container.querySelector(
    `[data-node-bottom-stack="${CSS.escape(nodeId)}"]`
  ) as HTMLElement | null;
  return el ? el.getBoundingClientRect() : null;
}
