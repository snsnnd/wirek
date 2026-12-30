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

const COL_GAP = 68;
const ROW_GAP = 32;
const ARCH_GAP_ABOVE_OWNER = 78;
const ARCH_GAP_BELOW_OWNER = 78;
const SCRATCH_GAP_BELOW = 120;
const CLUSTER_SAFE_GAP = 56;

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
  options?: {
    reverseLayout?: boolean;
    /** 节点外部浮层/徽章预留空间（流坐标像素，区分 top / bottom） */
    extraMargins?: Map<string, { top?: number; bottom?: number }>;
  }
): Promise<LayoutResult> {
  const reverseLayout = Boolean(options?.reverseLayout);
  const extraMargins = options?.extraMargins;
  const marginOf = (id: string) => ({
    top: Math.max(0, Math.round(extraMargins?.get(id)?.top || 0)),
    bottom: Math.max(0, Math.round(extraMargins?.get(id)?.bottom || 0)),
  });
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

  // 收集从上下端口出发、且仅服务于该宿主的子树（含渐进解锁串联链及嵌套上下分支）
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

  // 对簇内节点按内部有向边做稳定拓扑排序，确保渐进解锁链路 A -> B -> C 按顺序摆放
  const topoOrderCluster = (ids: string[]): string[] => {
    if (ids.length <= 1) return ids;
    const idSet = new Set(ids);
    const indeg = new Map<string, number>();
    const adj = new Map<string, string[]>();
    for (const id of ids) {
      indeg.set(id, 0);
      adj.set(id, []);
    }
    for (const e of validEdges) {
      if (idSet.has(e.source) && idSet.has(e.target) && e.source !== e.target) {
        const list = adj.get(e.source)!;
        if (!list.includes(e.target)) {
          list.push(e.target);
          indeg.set(e.target, (indeg.get(e.target) || 0) + 1);
        }
      }
    }
    const queue = ids.filter((id) => (indeg.get(id) || 0) === 0);
    const ordered: string[] = [];
    const placed = new Set<string>();
    while (queue.length > 0) {
      const cur = queue.shift()!;
      if (placed.has(cur)) continue;
      placed.add(cur);
      ordered.push(cur);
      for (const nxt of adj.get(cur) || []) {
        const nextDeg = (indeg.get(nxt) || 0) - 1;
        indeg.set(nxt, nextDeg);
        if (nextDeg === 0 && !placed.has(nxt)) {
          queue.push(nxt);
        }
      }
    }
    for (const id of ids) {
      if (!placed.has(id)) ordered.push(id);
    }
    return ordered;
  };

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
      outMap.set(ownerId, topoOrderCluster(collected));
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

  // 主干节点：非孤立、非已归属上下分支子树的节点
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
    const mg = marginOf(n.id);
    return {
      id: n.id,
      width: sz.w,
      height: sz.h + mg.top + mg.bottom,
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

  const layerGap = mainNodes.length >= 10 ? "72" : "96";
  const nodeGap = mainNodes.length >= 10 ? "52" : "64";
  const laid = await elk.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": reverseLayout ? "LEFT" : "RIGHT",
      // 按源头对齐（LONGEST_PATH_SOURCE），确保并行扇出兄弟节点对齐在同一列，不会向右漂移
      "elk.layered.layering.strategy": "LONGEST_PATH_SOURCE",
      "elk.layered.spacing.nodeNodeBetweenLayers": layerGap,
      "elk.spacing.nodeNode": nodeGap,
      "elk.spacing.edgeNode": "28",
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
      const mg = marginOf(ch.id);
      positions.set(ch.id, { x: Math.round(ch.x), y: Math.round(ch.y + mg.top) });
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
    const rowTopMargins: number[] = Array(rows).fill(0);
    const rowCardHeights: number[] = Array(rows).fill(0);
    const rowBotMargins: number[] = Array(rows).fill(0);
    ids.forEach((id, idx) => {
      const row = idx % rows;
      const mg = marginOf(id);
      const h = sizeMap.get(id)?.h || 72;
      rowTopMargins[row] = Math.max(rowTopMargins[row], mg.top);
      rowCardHeights[row] = Math.max(rowCardHeights[row], h);
      rowBotMargins[row] = Math.max(rowBotMargins[row], mg.bottom);
    });
    const rowEffHeights = rowCardHeights.map(
      (ch, r) => rowTopMargins[r] + ch + rowBotMargins[r]
    );
    const totalW = cols * maxW + (cols - 1) * COL_GAP;
    const totalH =
      rowEffHeights.reduce((acc, v) => acc + v, 0) + Math.max(0, rows - 1) * ROW_GAP;
    return { cols, rows, maxW, totalW, totalH, rowTopMargins, rowEffHeights };
  };

  // 3. 预计算宿主上下拱形尺寸：
  //    - 同列（X 相近）多个并行宿主按 Y 纵向拉开，避免下层宿主的顶部能力网覆盖上层宿主；
  //    - 不同列宿主仅在水平与垂直包围盒同时相交时，将右侧主干整体右移。
  interface OwnerArchMeta {
    ownerId: string;
    cx: number;
    left: number;
    right: number;
    topH: number;
    botH: number;
    minNodeX: number;
    envTop: number;
    envBottom: number;
  }

  const sortedOwners = mainNodes
    .filter((n) => (topClusters.has(n.id) || bottomClusters.has(n.id)) && positions.has(n.id))
    .sort((a, b) => positions.get(a.id)!.x - positions.get(b.id)!.x || positions.get(a.id)!.y - positions.get(b.id)!.y);

  const ownerMetas: OwnerArchMeta[] = sortedOwners.map((owner) => {
    const topIds = topClusters.get(owner.id) || [];
    const botIds = bottomClusters.get(owner.id) || [];
    const topB = topIds.length > 0 ? clusterBounds(topIds) : null;
    const botB = botIds.length > 0 ? clusterBounds(botIds) : null;
    const op = positions.get(owner.id)!;
    const osz = sizeMap.get(owner.id)!;
    const mg = marginOf(owner.id);
    const cx = op.x + osz.w / 2;
    const maxW = Math.max(osz.w, topB?.totalW || 0, botB?.totalW || 0);
    const topH = (topB ? topB.totalH + ARCH_GAP_ABOVE_OWNER : 0) + mg.top;
    const botH = (botB ? botB.totalH + ARCH_GAP_BELOW_OWNER : 0) + mg.bottom;
    return {
      ownerId: owner.id,
      cx,
      left: cx - maxW / 2,
      right: cx + maxW / 2,
      topH,
      botH,
      minNodeX: op.x,
      envTop: op.y - topH,
      envBottom: op.y + osz.h + botH,
    };
  });

  // 按 X 列分组（容差 80px）
  const columns: OwnerArchMeta[][] = [];
  for (const m of ownerMetas) {
    const lastCol = columns[columns.length - 1];
    if (lastCol && Math.abs(m.cx - lastCol[0].cx) < 80) {
      lastCol.push(m);
    } else {
      columns.push([m]);
    }
  }

  // 同列内纵向避让（仅推动同列更低位置的宿主，不影响无关列）
  for (const col of columns) {
    col.sort((a, b) => positions.get(a.ownerId)!.y - positions.get(b.ownerId)!.y);
    for (let i = 1; i < col.length; i++) {
      const prev = col[i - 1];
      const cur = col[i];
      const overlapY = prev.envBottom + CLUSTER_SAFE_GAP - cur.envTop;
      if (overlapY > 0) {
        const shiftY = Math.round(overlapY);
        const curPos = positions.get(cur.ownerId)!;
        const origY = curPos.y;
        curPos.y += shiftY;
        cur.envTop += shiftY;
        cur.envBottom += shiftY;
        // 同步下移同列内更靠下的其他主干节点（保持相对顺序不叠卡）
        for (const mn of mainNodes) {
          if (mn.id === cur.ownerId) continue;
          const mp = positions.get(mn.id);
          const msz = sizeMap.get(mn.id)!;
          if (!mp) continue;
          const sameCol = Math.abs(mp.x + msz.w / 2 - cur.cx) < 80;
          if (sameCol && mp.y > origY) {
            mp.y += shiftY;
          }
        }
        // 更新后续同列 owner 包围盒缓存
        for (let j = i + 1; j < col.length; j++) {
          const nextPos = positions.get(col[j].ownerId)!;
          const nextSz = sizeMap.get(col[j].ownerId)!;
          col[j].envTop = nextPos.y - col[j].topH;
          col[j].envBottom = nextPos.y + nextSz.h + col[j].botH;
        }
      }
    }
  }

  // 跨列水平避让（仅当水平与垂直包围盒均相交时才右移右侧主干）
  const colBounds = columns.map((col) => ({
    items: col,
    left: Math.min(...col.map((m) => m.left)),
    right: Math.max(...col.map((m) => m.right)),
    minNodeX: Math.min(...col.map((m) => m.minNodeX)),
    envTop: Math.min(...col.map((m) => m.envTop)),
    envBottom: Math.max(...col.map((m) => m.envBottom)),
  }));

  for (let i = 1; i < colBounds.length; i++) {
    const prev = colBounds[i - 1];
    const cur = colBounds[i];
    const verticalIntersects = !(cur.envBottom + 24 < prev.envTop || cur.envTop - 24 > prev.envBottom);
    const overlapX = prev.right + CLUSTER_SAFE_GAP - cur.left;
    if (verticalIntersects && overlapX > 0) {
      const shiftX = Math.round(overlapX);
      const cutX = cur.minNodeX;
      for (const mn of mainNodes) {
        const mp = positions.get(mn.id);
        if (mp && mp.x >= cutX - 4) {
          mp.x += shiftX;
        }
      }
      for (let j = i; j < colBounds.length; j++) {
        colBounds[j].left += shiftX;
        colBounds[j].right += shiftX;
        colBounds[j].minNodeX += shiftX;
        for (const m of colBounds[j].items) {
          m.cx += shiftX;
          m.left += shiftX;
          m.right += shiftX;
          m.minNodeX += shiftX;
        }
      }
    }
  }

  // 整体下移主干，确保最高顶部能力层留出 >= 48px 安全边距（不进入负 Y）
  const minAllTop = Math.min(
    ...mainNodes.map((n) => positions.get(n.id)?.y ?? 0),
    ...ownerMetas.map((m) => m.envTop)
  );
  if (Number.isFinite(minAllTop) && minAllTop < 48) {
    const shiftY = Math.round(48 - minAllTop);
    for (const mn of mainNodes) {
      const mp = positions.get(mn.id);
      if (mp) mp.y += shiftY;
    }
  }

  // 4. 摆放每个宿主的上方 cap 对称网格与下方 hook 网格（并自动翻转左侧卡片 flipX）
  const placeArch = (ownerId: string, ids: string[], above: boolean) => {
    const op = positions.get(ownerId);
    const osz = sizeMap.get(ownerId);
    if (!op || !osz || ids.length === 0) return;

    const b = clusterBounds(ids);
    const mg = marginOf(ownerId);
    const ownerCenterX = op.x + osz.w / 2;
    const startX = ownerCenterX - b.totalW / 2;
    const baseY = above
      ? op.y - mg.top - ARCH_GAP_ABOVE_OWNER - b.totalH
      : op.y + osz.h + mg.bottom + ARCH_GAP_BELOW_OWNER;

    const rowOffsets: number[] = [];
    let accY = 0;
    for (let r = 0; r < b.rows; r++) {
      rowOffsets.push(accY + b.rowTopMargins[r]);
      accY += b.rowEffHeights[r] + ROW_GAP;
    }

    ids.forEach((id, idx) => {
      // 按列优先填充（每列形成整齐的垂直总线通道，避免连线穿过中间卡片）
      const col = Math.floor(idx / b.rows);
      const row = idx % b.rows;
      const x = Math.round(startX + col * (b.maxW + COL_GAP));
      const y = Math.round(baseY + rowOffsets[row]);
      positions.set(id, { x, y });

      // PCB 总线式翻转规则（零穿卡，正向/反向画布几何一致）：
      // - 仅 1 列：flipX = false（左侧总线）
      // - 2 列及以上：最右列 flipX = true（右侧外置总线），其余列 flipX = false（左侧/通道总线）
      const isRightmostCol = b.cols >= 2 && col === b.cols - 1;
      flipXUpdates.set(id, isRightmostCol);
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
      const mg = marginOf(id);
      if (p.x < minX) minX = p.x;
      if (p.y + sz.h + mg.bottom > maxY) maxY = p.y + sz.h + mg.bottom;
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
