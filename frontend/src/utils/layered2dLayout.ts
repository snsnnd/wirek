/**
 * 2D 分层智能自动布局（面向白盒 Agent Harness 画布）：
 *
 * 解决原生 ELK 将上下端口分支混入主干导致“一条长蛇线”的问题。
 * 分类依据完全由端口方向驱动（零硬编码端口名）：
 *   1. 主干边（左/右端口，left / right）：交给 ELK 做左 → 右分层布局（并行扇出、汇合、条件分支自然展开）；
 *   2. 上方分支层（top 端口，兼容节点 flipY）：围绕每个宿主节点排成紧凑对称的 2~3 列网格，
 *      左侧卡片自动设置 flipX=true（入线口朝右指向宿主）、右侧保持 flipX=false，避免跨线遮挡；
 *   3. 下方分支层（bottom 端口，兼容节点 flipY）：排在宿主节点正下方对称网格，与上方清晰分离；
 *   4. 左下孤立临时区：未连接任何边的临时/草稿节点统一收纳到底部左侧一排。
 *
 * 端口方向依次读取：节点自身 top_ports/bottom_ports 声明 -> portRegistry.getPortSpec(port).position。
 */
import type { Edge, Node } from "@xyflow/react";
import { getPortSpec } from "../registries/portRegistry";

export interface LayoutResult {
  positions: Map<string, { x: number; y: number }>;
  flipXUpdates: Map<string, boolean>;
}

const COL_GAP = 48;
const ROW_GAP = 54;
const ARCH_GAP_ABOVE_OWNER = 86;
const ARCH_GAP_BELOW_OWNER = 86;
const SCRATCH_GAP_BELOW = 120;
const CLUSTER_SAFE_GAP = 48;

function getNodeSize(n: Node): { w: number; h: number } {
  const outPorts = Array.isArray((n.data as any)?.ports) ? (n.data as any).ports : ["out"];
  const w = Math.max(220, Math.round((n as any).measured?.width || (n as any).width || 240));
  const defaultH = (n.data as any)?.save_as ? 92 : outPorts.length > 2 ? 88 : 72;
  const h = Math.max(56, Math.round((n as any).measured?.height || (n as any).height || defaultH));
  return { w, h };
}

type EdgeAxis = "main" | "top" | "bottom";

function getEdgePortAxis(edge: Edge, sourceNode?: Node): EdgeAxis {
  const port = String(edge.sourceHandle || "out");
  const data = (sourceNode?.data as any) || {};
  const flipY = Boolean(data.flipY);
  const topPorts: string[] = Array.isArray(data.top_ports) ? data.top_ports : [];
  const bottomPorts: string[] = Array.isArray(data.bottom_ports) ? data.bottom_ports : [];

  if (topPorts.includes(port)) return flipY ? "bottom" : "top";
  if (bottomPorts.includes(port)) return flipY ? "top" : "bottom";

  const pos = getPortSpec(port).position;
  if (pos === "top") return flipY ? "bottom" : "top";
  if (pos === "bottom") return flipY ? "top" : "bottom";
  return "main";
}

export async function computeLayered2DLayout(
  elk: any,
  nodes: Node[],
  edges: Edge[],
  options?: { reverseLayout?: boolean }
): Promise<LayoutResult> {
  const reverseLayout = Boolean(options?.reverseLayout);
  const positions = new Map<string, { x: number; y: number }>();
  const flipXUpdates = new Map<string, boolean>();
  if (nodes.length === 0) return { positions, flipXUpdates };

  const nodeMap = new Map<string, Node>();
  const sizeMap = new Map<string, { w: number; h: number }>();
  for (const n of nodes) {
    nodeMap.set(n.id, n);
    sizeMap.set(n.id, getNodeSize(n));
  }

  const validEdges = edges.filter(
    (e) => nodeMap.has(e.source) && nodeMap.has(e.target) && e.source !== e.target
  );

  // 1. 按端口方向动态识别度数、主干边（左右端口）与垂直分支（上下端口）
  const allAdjCount = new Map<string, number>();
  const directTopChildren = new Map<string, string[]>();
  const directBottomChildren = new Map<string, string[]>();
  const incomingVerticalBranch = new Set<string>();
  const outAllAdj = new Map<string, string[]>();
  const mainEdges: Edge[] = [];

  for (const e of validEdges) {
    allAdjCount.set(e.source, (allAdjCount.get(e.source) || 0) + 1);
    allAdjCount.set(e.target, (allAdjCount.get(e.target) || 0) + 1);
    const allList = outAllAdj.get(e.source) || [];
    allList.push(e.target);
    outAllAdj.set(e.source, allList);

    const axis = getEdgePortAxis(e, nodeMap.get(e.source));
    if (axis === "top") {
      const list = directTopChildren.get(e.source) || [];
      if (!list.includes(e.target)) list.push(e.target);
      directTopChildren.set(e.source, list);
      incomingVerticalBranch.add(e.target);
    } else if (axis === "bottom") {
      const list = directBottomChildren.get(e.source) || [];
      if (!list.includes(e.target)) list.push(e.target);
      directBottomChildren.set(e.source, list);
      incomingVerticalBranch.add(e.target);
    } else {
      mainEdges.push(e);
    }
  }

  // 孤立节点：完全没有任何连线
  const isolatedIds = nodes
    .filter((n) => (allAdjCount.get(n.id) || 0) === 0)
    .map((n) => n.id);
  const isolatedSet = new Set(isolatedIds);

  // 收集从上下端口出发、且仅服务于该宿主的子树（含渐进解锁串联链）
  const topClusters = new Map<string, string[]>();
  const bottomClusters = new Map<string, string[]>();
  const assignedSubNodes = new Set<string>();

  const ownerNodes = nodes.filter(
    (n) => (directTopChildren.has(n.id) || directBottomChildren.has(n.id)) && !incomingVerticalBranch.has(n.id)
  );

  // 判断某节点是否属于主干（非上下分支根）
  const mainRoots = new Set<string>();
  for (const n of nodes) {
    if (!isolatedSet.has(n.id) && !incomingVerticalBranch.has(n.id)) {
      mainRoots.add(n.id);
    }
  }

  const collectCluster = (roots: string[], ownerId: string, outMap: Map<string, string[]>) => {
    const collected: string[] = [];
    const queue = [...roots];
    const seen = new Set<string>([ownerId]);
    while (queue.length > 0) {
      const cur = queue.shift()!;
      if (seen.has(cur) || assignedSubNodes.has(cur) || mainRoots.has(cur)) continue;
      seen.add(cur);
      assignedSubNodes.add(cur);
      collected.push(cur);
      for (const nxt of outAllAdj.get(cur) || []) {
        if (!seen.has(nxt) && !mainRoots.has(nxt)) {
          queue.push(nxt);
        }
      }
    }
    if (collected.length > 0) {
      outMap.set(ownerId, collected);
    }
  };

  for (const owner of ownerNodes) {
    if (directTopChildren.has(owner.id)) {
      collectCluster(directTopChildren.get(owner.id)!, owner.id, topClusters);
    }
    if (directBottomChildren.has(owner.id)) {
      collectCluster(directBottomChildren.get(owner.id)!, owner.id, bottomClusters);
    }
  }

  // 主干节点：非孤立、非已归属 cap/hook 子树的节点
  const mainNodes = nodes.filter((n) => !isolatedSet.has(n.id) && !assignedSubNodes.has(n.id));
  const mainNodeIds = new Set(mainNodes.map((n) => n.id));
  const spineEdges = mainEdges.filter((e) => mainNodeIds.has(e.source) && mainNodeIds.has(e.target));

  // 若整张图都是孤立节点，直接排成简洁网格
  if (mainNodes.length === 0) {
    const cols = Math.max(1, Math.min(4, Math.ceil(Math.sqrt(nodes.length))));
    nodes.forEach((n, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      positions.set(n.id, { x: 80 + col * 300, y: 80 + row * 140 });
    });
    return { positions, flipXUpdates };
  }

  // 2. 用 ELK 对主干进行左 → 右分层布局
  const nodePortsMap = new Map<string, string[]>();
  const elkNodes = mainNodes.map((n) => {
    const rawPorts = (n.data as any)?.ports;
    const outPorts: string[] =
      Array.isArray(rawPorts) && rawPorts.length > 0 ? rawPorts : ["out"];
    nodePortsMap.set(n.id, outPorts);
    const sz = sizeMap.get(n.id)!;
    return {
      id: n.id,
      width: sz.w,
      height: sz.h,
      layoutOptions: { "org.eclipse.elk.portConstraints": "FIXED_ORDER" },
      ports: [
        {
          id: `${n.id}::in`,
          layoutOptions: { "org.eclipse.elk.port.side": reverseLayout ? "EAST" : "WEST" },
        },
        ...outPorts.map((p, idx) => ({
          id: `${n.id}::out::${p}`,
          layoutOptions: {
            "org.eclipse.elk.port.side": reverseLayout ? "WEST" : "EAST",
            "org.eclipse.elk.port.index": String(idx),
          },
        })),
      ],
    };
  });

  const elkEdges = spineEdges.map((e, idx) => {
    const validPorts = nodePortsMap.get(e.source) || ["out"];
    const rawPort = e.sourceHandle || "out";
    const usePort = validPorts.includes(rawPort) ? rawPort : validPorts[0];
    return {
      id: e.id || `edge_${idx}`,
      sources: [`${e.source}::out::${usePort}`],
      targets: [`${e.target}::in`],
    };
  });

  const laid = await elk.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": reverseLayout ? "LEFT" : "RIGHT",
      "elk.layered.spacing.nodeNodeBetweenLayers": "96",
      "elk.spacing.nodeNode": "64",
      "elk.spacing.edgeNode": "32",
      "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
      "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
      "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
      "elk.separateConnectedComponents": "true",
      "elk.spacing.componentComponent": "80",
      "elk.padding": "[top=60,left=80,bottom=60,right=80]",
    },
    children: elkNodes,
    edges: elkEdges,
  });

  for (const ch of laid.children || []) {
    if (typeof ch.x === "number" && typeof ch.y === "number") {
      positions.set(ch.id, { x: Math.round(ch.x), y: Math.round(ch.y) });
    }
  }

  // 3. 预计算每个宿主 cap/hook 网格尺寸，避免相邻宿主的能力拱形互相重叠
  const chooseCols = (count: number): number => {
    if (count <= 1) return 1;
    if (count === 2) return 2;
    if (count <= 4) return 2;
    return 3;
  };

  const clusterBounds = (ids: string[]) => {
    const cols = chooseCols(ids.length);
    const rows = Math.ceil(ids.length / cols);
    const maxW = Math.max(...ids.map((id) => sizeMap.get(id)?.w || 240));
    const maxH = Math.max(...ids.map((id) => sizeMap.get(id)?.h || 72));
    const totalW = cols * maxW + (cols - 1) * COL_GAP;
    const totalH = rows * maxH + (rows - 1) * ROW_GAP;
    return { cols, rows, maxW, maxH, totalW, totalH };
  };

  let maxTopNeeded = 0;
  const ownerArchRanges: Array<{ ownerId: string; centerX: number; left: number; right: number; totalW: number }> = [];

  const sortedOwners = mainNodes
    .filter((n) => (topClusters.has(n.id) || bottomClusters.has(n.id)) && positions.has(n.id))
    .sort((a, b) => positions.get(a.id)!.x - positions.get(b.id)!.x);

  for (const owner of sortedOwners) {
    const topIds = topClusters.get(owner.id) || [];
    const botIds = bottomClusters.get(owner.id) || [];
    const topB = topIds.length > 0 ? clusterBounds(topIds) : null;
    const botB = botIds.length > 0 ? clusterBounds(botIds) : null;
    const op = positions.get(owner.id)!;
    const osz = sizeMap.get(owner.id)!;
    const cx = op.x + osz.w / 2;
    if (topB) {
      maxTopNeeded = Math.max(maxTopNeeded, topB.totalH + ARCH_GAP_ABOVE_OWNER);
    }
    const maxW = Math.max(topB?.totalW || 0, botB?.totalW || 0);
    ownerArchRanges.push({
      ownerId: owner.id,
      centerX: cx,
      left: cx - maxW / 2,
      right: cx + maxW / 2,
      totalW: maxW,
    });
  }

  // 若相邻宿主的能力拱形水平重叠，将右侧所有主干节点整体右移
  for (let i = 1; i < ownerArchRanges.length; i++) {
    const prev = ownerArchRanges[i - 1];
    const cur = ownerArchRanges[i];
    const overlap = prev.right + CLUSTER_SAFE_GAP - cur.left;
    if (overlap > 0) {
      const shiftX = Math.round(overlap);
      const curOwnerX = positions.get(cur.ownerId)!.x;
      for (const mn of mainNodes) {
        const mp = positions.get(mn.id);
        if (mp && mp.x >= curOwnerX - 4) {
          mp.x += shiftX;
        }
      }
      for (let j = i; j < ownerArchRanges.length; j++) {
        ownerArchRanges[j].centerX += shiftX;
        ownerArchRanges[j].left += shiftX;
        ownerArchRanges[j].right += shiftX;
      }
    }
  }

  // 整体下移主干，为顶部能力层留出充裕空间
  if (maxTopNeeded > 0) {
    const minMainY = Math.min(...mainNodes.map((n) => positions.get(n.id)?.y ?? 0));
    const desiredMinMainY = 48 + maxTopNeeded;
    const shiftY = Math.max(0, Math.round(desiredMinMainY - minMainY));
    if (shiftY > 0) {
      for (const mn of mainNodes) {
        const mp = positions.get(mn.id);
        if (mp) mp.y += shiftY;
      }
    }
  }

  // 4. 摆放每个宿主的上方 cap 对称网格与下方 hook 网格（并自动翻转左侧卡片 flipX）
  const placeArch = (ownerId: string, ids: string[], above: boolean) => {
    const op = positions.get(ownerId);
    const osz = sizeMap.get(ownerId);
    if (!op || !osz || ids.length === 0) return;

    const b = clusterBounds(ids);
    const ownerCenterX = op.x + osz.w / 2;
    const startX = ownerCenterX - b.totalW / 2;
    const baseY = above
      ? op.y - ARCH_GAP_ABOVE_OWNER - b.totalH
      : op.y + osz.h + ARCH_GAP_BELOW_OWNER;

    ids.forEach((id, idx) => {
      const row = Math.floor(idx / b.cols);
      const col = idx % b.cols;
      // 若最后一行未满，居中对齐
      const itemsInRow = row === b.rows - 1 ? ids.length - row * b.cols : b.cols;
      const rowW = itemsInRow * b.maxW + (itemsInRow - 1) * COL_GAP;
      const rowStartX = ownerCenterX - rowW / 2;
      const x = Math.round(itemsInRow < b.cols ? rowStartX + col * (b.maxW + COL_GAP) : startX + col * (b.maxW + COL_GAP));
      const y = Math.round(baseY + row * (b.maxH + ROW_GAP));
      positions.set(id, { x, y });

      // 仅在非全局镜像模式下，让宿主左侧的能力卡入线口朝右对着宿主
      if (!reverseLayout) {
        const cardCenterX = x + (sizeMap.get(id)?.w || 240) / 2;
        flipXUpdates.set(id, cardCenterX < ownerCenterX - 16);
      }
    });
  };

  for (const [ownerId, ids] of topClusters.entries()) {
    placeArch(ownerId, ids, true);
  }
  for (const [ownerId, ids] of bottomClusters.entries()) {
    placeArch(ownerId, ids, false);
  }

  // 5. 将孤立临时节点统一收纳到左下角一排
  if (isolatedIds.length > 0) {
    let minX = Infinity;
    let maxY = -Infinity;
    for (const [id, p] of positions.entries()) {
      const sz = sizeMap.get(id) || { w: 240, h: 72 };
      if (p.x < minX) minX = p.x;
      if (p.y + sz.h > maxY) maxY = p.y + sz.h;
    }
    const baseX = Number.isFinite(minX) ? minX : 80;
    const baseY = Number.isFinite(maxY) ? maxY + SCRATCH_GAP_BELOW : 80;
    let curX = baseX;
    for (const id of isolatedIds) {
      const sz = sizeMap.get(id) || { w: 240, h: 72 };
      positions.set(id, { x: Math.round(curX), y: Math.round(baseY) });
      curX += sz.w + COL_GAP;
    }
  }

  return { positions, flipXUpdates };
}
