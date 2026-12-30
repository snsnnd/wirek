/**
 * 节点右键菜单注册表（Node Context Menu Registry）：
 * 允许核心画布与各插件（如 harness / testing / control）按声明式规则注册节点右键与 ⋯ 菜单项，
 * 并通过 resolveEffectiveProvider 动态感知节点的实际模型提供商（节点参数 > 流程/环境 > 最近输出）。
 */
export type NodeMenuGroup = "primary" | "harness" | "view" | "transform" | "danger";

export type NodeMenuIconKey =
  | "sliders"
  | "play"
  | "jump"
  | "pin"
  | "pin_off"
  | "terminal"
  | "coins"
  | "gauge"
  | "history"
  | "copy"
  | "flip_x"
  | "flip_y"
  | "trash";

export interface SiwcQuotaWindow {
  id: string;
  label: string;
  used_percent: number;
  remaining_percent: number;
  resets_at?: string | number;
}

export interface SiwcQuotaSnapshot {
  ok: boolean;
  source: "wham" | "local_fallback" | "unauthenticated" | string;
  authenticated: boolean;
  plan_type?: string;
  account?: { sub?: string; email?: string; name?: string };
  windows?: SiwcQuotaWindow[];
  expires_in_s?: number;
  warning?: string;
  fetched_at?: number;
}

export interface NodeMenuActions {
  openPopover: () => void;
  toggleStart: () => void;
  openSubflow: (flowId: string) => void;
  openScript: (scriptName: string) => void;
  togglePinOutput: () => void;
  togglePinBelow: () => void;
  togglePinToken: () => void;
  togglePinQuota: () => void;
  openSiwcQuota: () => void;
  openHarnessSession: (sessionId: string) => void;
  duplicate: () => void;
  flipX: () => void;
  flipY: () => void;
  deleteNode: () => void;
  closeMenu: () => void;
}

export interface NodeMenuContext {
  nodeId: string;
  action: string;
  params: Record<string, any>;
  isStart: boolean;
  flipX: boolean;
  flipY: boolean;
  scriptName?: string;
  hasOutput: boolean;
  effectiveProvider: string;
  effectiveModel: string;
  isPinnedOutput: boolean;
  isPinnedBelow: boolean;
  isPinnedToken: boolean;
  isPinnedQuota: boolean;
  siwcQuota?: SiwcQuotaSnapshot | null;
  shortcuts: {
    duplicateNode: string;
    flipHorizontal: string;
    flipVertical: string;
  };
  actions: NodeMenuActions;
}

export interface NodeMenuItemSpec {
  id: string;
  group: NodeMenuGroup;
  order?: number;
  label: string | ((ctx: NodeMenuContext) => string);
  icon?: NodeMenuIconKey | ((ctx: NodeMenuContext) => NodeMenuIconKey);
  tone?: "default" | "emerald" | "indigo" | "amber" | "violet" | "danger";
  shortcut?: (ctx: NodeMenuContext) => string;
  badge?: (ctx: NodeMenuContext) => string;
  when?: (ctx: NodeMenuContext) => boolean;
  onClick: (ctx: NodeMenuContext) => void;
}

export interface ResolvedNodeMenuItem {
  id: string;
  group: NodeMenuGroup;
  label: string;
  icon?: NodeMenuIconKey;
  tone: "default" | "emerald" | "indigo" | "amber" | "violet" | "danger";
  shortcut?: string;
  badge?: string;
  onClick: () => void;
}

const GROUP_ORDER: NodeMenuGroup[] = ["primary", "harness", "view", "transform", "danger"];
const _MENU_REGISTRY = new Map<string, NodeMenuItemSpec>();

/** 统一解析节点生效的 LLM Provider（节点显式参数 > 流程变量 > 最近一次执行输出）。 */
export function resolveEffectiveProvider(
  params: Record<string, any> | undefined,
  flowVars?: Record<string, any>,
  latestOutput?: Record<string, any> | null
): string {
  const raw =
    params?.provider ||
    flowVars?.harness_provider ||
    flowVars?.llm_provider ||
    latestOutput?.provider ||
    "";
  const norm = String(raw).trim().toLowerCase();
  if (norm === "chatgpt_oauth" || norm === "siwc") return "openai_siwc";
  return norm;
}

export function resolveEffectiveModel(
  params: Record<string, any> | undefined,
  flowVars?: Record<string, any>,
  latestOutput?: Record<string, any> | null
): string {
  return String(
    params?.model ||
      flowVars?.harness_model ||
      flowVars?.llm_model ||
      latestOutput?.model ||
      ""
  ).trim();
}

export function isSiwcProvider(provider: string): boolean {
  const p = String(provider || "").trim().toLowerCase();
  return p === "openai_siwc" || p === "chatgpt_oauth" || p === "siwc";
}

export function registerNodeMenuItem(spec: NodeMenuItemSpec): void {
  if (!spec.id) return;
  _MENU_REGISTRY.set(spec.id, spec);
}

export function unregisterNodeMenuItem(id: string): void {
  _MENU_REGISTRY.delete(id);
}

export function resolveNodeMenuGroups(ctx: NodeMenuContext): ResolvedNodeMenuItem[][] {
  const grouped = new Map<NodeMenuGroup, Array<{ order: number; item: ResolvedNodeMenuItem }>>();
  for (const g of GROUP_ORDER) grouped.set(g, []);

  for (const spec of _MENU_REGISTRY.values()) {
    if (spec.when && !spec.when(ctx)) continue;
    const resolved: ResolvedNodeMenuItem = {
      id: spec.id,
      group: spec.group,
      label: typeof spec.label === "function" ? spec.label(ctx) : spec.label,
      icon: typeof spec.icon === "function" ? spec.icon(ctx) : spec.icon,
      tone: spec.tone || "default",
      shortcut: spec.shortcut ? spec.shortcut(ctx) : undefined,
      badge: spec.badge ? spec.badge(ctx) : undefined,
      onClick: () => spec.onClick(ctx),
    };
    const bucket = grouped.get(spec.group) || grouped.get("primary")!;
    bucket.push({ order: spec.order ?? 50, item: resolved });
  }

  const out: ResolvedNodeMenuItem[][] = [];
  for (const g of GROUP_ORDER) {
    const arr = grouped.get(g) || [];
    if (arr.length === 0) continue;
    arr.sort((a, b) => a.order - b.order);
    out.push(arr.map((x) => x.item));
  }
  return out;
}

// --- 内置通用与 Harness 菜单项注册 ---

registerNodeMenuItem({
  id: "core.open_popover",
  group: "primary",
  order: 10,
  label: "打开属性与输出",
  icon: "sliders",
  onClick: (ctx) => ctx.actions.openPopover(),
});

registerNodeMenuItem({
  id: "core.toggle_start",
  group: "primary",
  order: 20,
  label: (ctx) => (ctx.isStart ? "取消启动节点" : "设为启动节点"),
  icon: "play",
  tone: "emerald",
  onClick: (ctx) => ctx.actions.toggleStart(),
});

registerNodeMenuItem({
  id: "core.open_subflow",
  group: "primary",
  order: 30,
  label: "进入子流程定义",
  icon: "jump",
  tone: "indigo",
  when: (ctx) => ctx.action === "control.call_flow" && Boolean(ctx.params?.flow_id),
  onClick: (ctx) => {
    ctx.actions.openSubflow(String(ctx.params.flow_id));
    ctx.actions.closeMenu();
  },
});

registerNodeMenuItem({
  id: "core.open_script",
  group: "primary",
  order: 35,
  label: "查看脚本定义",
  icon: "jump",
  tone: "amber",
  when: (ctx) => Boolean(ctx.scriptName),
  onClick: (ctx) => {
    if (ctx.scriptName) ctx.actions.openScript(ctx.scriptName);
    ctx.actions.closeMenu();
  },
});

// Harness 专属观测与非执行类交互操作（从属性栏收口至此）
registerNodeMenuItem({
  id: "harness.toggle_token_badge",
  group: "harness",
  order: 10,
  label: (ctx) => (ctx.isPinnedToken ? "取消固定 Token 徽章" : "固定 Token 消耗徽章"),
  icon: "coins",
  tone: "violet",
  when: (ctx) => ctx.action === "harness.agent" || ctx.action === "harness.model",
  onClick: (ctx) => {
    ctx.actions.togglePinToken();
    ctx.actions.closeMenu();
  },
});

registerNodeMenuItem({
  id: "harness.siwc_quota_inspect",
  group: "harness",
  order: 20,
  label: "查看 GPT 5h / 7d 额度",
  icon: "gauge",
  tone: "emerald",
  when: (ctx) =>
    (ctx.action === "harness.agent" || ctx.action === "harness.model") &&
    isSiwcProvider(ctx.effectiveProvider),
  badge: (ctx) => {
    const w5 = ctx.siwcQuota?.windows?.find((w) => w.id === "5h");
    if (w5) return `5h 剩 ${Math.round(w5.remaining_percent)}%`;
    return ctx.siwcQuota?.authenticated ? "SIWC" : "未登录";
  },
  onClick: (ctx) => {
    ctx.actions.openSiwcQuota();
    ctx.actions.closeMenu();
  },
});

registerNodeMenuItem({
  id: "harness.toggle_quota_badge",
  group: "harness",
  order: 25,
  label: (ctx) => (ctx.isPinnedQuota ? "隐藏 GPT 额度徽章" : "显示 GPT 额度徽章"),
  icon: "gauge",
  tone: "emerald",
  when: (ctx) =>
    (ctx.action === "harness.agent" || ctx.action === "harness.model") &&
    isSiwcProvider(ctx.effectiveProvider),
  onClick: (ctx) => {
    ctx.actions.togglePinQuota();
    ctx.actions.closeMenu();
  },
});

registerNodeMenuItem({
  id: "harness.open_session",
  group: "harness",
  order: 30,
  label: "打开关联会话历史",
  icon: "history",
  tone: "violet",
  when: (ctx) =>
    ctx.action.startsWith("harness.") && Boolean(String(ctx.params?.session_id || "").trim()),
  onClick: (ctx) => {
    ctx.actions.openHarnessSession(String(ctx.params.session_id).trim());
    ctx.actions.closeMenu();
  },
});

// 视图固定类
registerNodeMenuItem({
  id: "view.toggle_pin_dock",
  group: "view",
  order: 10,
  label: (ctx) => (ctx.isPinnedOutput ? "取消固定输出" : "固定输出到看板"),
  icon: (ctx) => (ctx.isPinnedOutput ? "pin_off" : "pin"),
  tone: "indigo",
  onClick: (ctx) => {
    ctx.actions.togglePinOutput();
    ctx.actions.closeMenu();
  },
});

registerNodeMenuItem({
  id: "view.toggle_pin_below",
  group: "view",
  order: 20,
  label: (ctx) => (ctx.isPinnedBelow ? "取消节点下方固定输出" : "固定实时输出到节点下方"),
  icon: "terminal",
  tone: "emerald",
  onClick: (ctx) => {
    ctx.actions.togglePinBelow();
    ctx.actions.closeMenu();
  },
});

// 编排与变换类
registerNodeMenuItem({
  id: "transform.duplicate",
  group: "transform",
  order: 10,
  label: "复制节点",
  icon: "copy",
  shortcut: (ctx) => ctx.shortcuts.duplicateNode,
  onClick: (ctx) => ctx.actions.duplicate(),
});

registerNodeMenuItem({
  id: "transform.flip_x",
  group: "transform",
  order: 20,
  label: (ctx) => (ctx.flipX ? "恢复节点水平方向" : "水平镜像翻转节点"),
  icon: "flip_x",
  tone: "indigo",
  shortcut: (ctx) => ctx.shortcuts.flipHorizontal,
  onClick: (ctx) => ctx.actions.flipX(),
});

registerNodeMenuItem({
  id: "transform.flip_y",
  group: "transform",
  order: 30,
  label: (ctx) => (ctx.flipY ? "恢复节点垂直方向" : "垂直镜像翻转节点"),
  icon: "flip_y",
  tone: "indigo",
  shortcut: (ctx) => ctx.shortcuts.flipVertical,
  onClick: (ctx) => ctx.actions.flipY(),
});

// 危险操作
registerNodeMenuItem({
  id: "danger.delete",
  group: "danger",
  order: 90,
  label: "删除节点",
  icon: "trash",
  tone: "danger",
  onClick: (ctx) => ctx.actions.deleteNode(),
});
