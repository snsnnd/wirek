/**
 * 节点卡片装饰/徽章注册表（Node Decoration Registry）：
 * 允许插件为画布节点动态挂载状态徽章（如 GPT 5h/7d 额度徽章、慢节点耗时预警、基线状态等），
 * 消除 FlowCanvasPane 中硬编码的节点徽章判断分支。
 */
import { isSiwcProvider, SiwcQuotaSnapshot } from "./nodeMenuRegistry";

export type DecorationTone = "ok" | "warn" | "danger" | "info" | "muted";

export interface NodeDecorationBadge {
  id: string;
  label: string;
  tone: DecorationTone;
  title?: string;
  onClick?: () => void;
}

export interface NodeDecorationContext {
  nodeId: string;
  action: string;
  params: Record<string, any>;
  status?: string;
  effectiveProvider: string;
  latestOutput?: Record<string, any> | null;
  durationMs?: number;
  isQuotaHidden: boolean;
  siwcQuota?: SiwcQuotaSnapshot | null;
  onOpenSiwcQuota: () => void;
}

export interface NodeDecorationProviderSpec {
  id: string;
  order?: number;
  resolve: (ctx: NodeDecorationContext) => NodeDecorationBadge | null;
}

const _DECORATIONS = new Map<string, NodeDecorationProviderSpec>();

export function registerNodeDecoration(spec: NodeDecorationProviderSpec): void {
  if (!spec.id) return;
  _DECORATIONS.set(spec.id, spec);
}

export function unregisterNodeDecoration(id: string): void {
  _DECORATIONS.delete(id);
}

export function resolveNodeDecorations(ctx: NodeDecorationContext): NodeDecorationBadge[] {
  const ordered = Array.from(_DECORATIONS.values()).sort(
    (a, b) => (a.order ?? 50) - (b.order ?? 50)
  );
  const out: NodeDecorationBadge[] = [];
  for (const spec of ordered) {
    const badge = spec.resolve(ctx);
    if (badge) out.push(badge);
  }
  return out;
}

// --- 内置装饰徽章注册 ---

registerNodeDecoration({
  id: "harness.siwc_quota_badge",
  order: 10,
  resolve: (ctx) => {
    const isHarnessLlm = ctx.action === "harness.agent" || ctx.action === "harness.model";
    if (!isHarnessLlm || !isSiwcProvider(ctx.effectiveProvider) || ctx.isQuotaHidden) {
      return null;
    }
    const w5 = ctx.siwcQuota?.windows?.find((w) => w.id === "5h");
    const w7 = ctx.siwcQuota?.windows?.find((w) => w.id === "7d");
    if (w5) {
      const minRem = Math.min(w5.remaining_percent, w7 ? w7.remaining_percent : 100);
      return {
        id: "harness.siwc_quota_badge",
        label: w7
          ? `GPT 5h ${Math.round(w5.remaining_percent)}% · 7d ${Math.round(w7.remaining_percent)}%`
          : `GPT 5h 剩 ${Math.round(w5.remaining_percent)}%`,
        tone: minRem <= 15 ? "danger" : minRem <= 35 ? "warn" : "ok",
        title: "点击查看 GPT 5h / 7d 额度详情",
        onClick: ctx.onOpenSiwcQuota,
      };
    }
    return {
      id: "harness.siwc_quota_badge",
      label: ctx.siwcQuota?.authenticated ? "GPT · SIWC 已登录" : "GPT · SIWC 未登录",
      tone: ctx.siwcQuota?.authenticated ? "ok" : "muted",
      title: "点击查看或刷新 GPT SIWC 登录与额度状态",
      onClick: ctx.onOpenSiwcQuota,
    };
  },
});

registerNodeDecoration({
  id: "testing.eval_pass_rate_badge",
  order: 20,
  resolve: (ctx) => {
    if (ctx.action !== "testing.eval_suite" || !ctx.latestOutput) return null;
    const rate = ctx.latestOutput?.pass_rate;
    if (typeof rate !== "number") return null;
    return {
      id: "testing.eval_pass_rate_badge",
      label: `评测通过率 ${rate}%`,
      tone: rate >= 95 ? "ok" : rate >= 80 ? "warn" : "danger",
      title: `通过 ${ctx.latestOutput?.passed ?? 0}/${ctx.latestOutput?.total ?? 0}`,
    };
  },
});

registerNodeDecoration({
  id: "notify.mailbox_badge",
  order: 25,
  resolve: (ctx) => {
    if (ctx.action !== "notify.read") return null;
    const recipient = String(ctx.params?.recipient || ctx.latestOutput?.recipient || "*").trim() || "*";
    const count = ctx.latestOutput?.count;
    if (typeof count === "number") {
      return {
        id: "notify.mailbox_badge",
        label: `收件箱 @${recipient} · ${count} 条`,
        tone: count > 0 ? "info" : "muted",
        title: `收件人: ${recipient}，本次拉取 ${count} 条消息`,
      };
    }
    return {
      id: "notify.mailbox_badge",
      label: `收件箱 @${recipient}`,
      tone: "info",
      title: `等待读取 @${recipient} 的异步邮箱消息`,
    };
  },
});

registerNodeDecoration({
  id: "harness.arbitrate_badge",
  order: 26,
  resolve: (ctx) => {
    if (ctx.action !== "harness.arbitrate") return null;
    const out = ctx.latestOutput;
    const strategy = String(out?.strategy || ctx.params?.strategy || "all_pass");
    if (out && typeof out.total_count === "number") {
      const conflicts = Array.isArray(out.conflicts) ? out.conflicts.length : 0;
      const passed = Number(out.passed_count ?? 0);
      const total = Number(out.total_count ?? 0);
      const ok = out.decision === "pass";
      return {
        id: "harness.arbitrate_badge",
        label:
          conflicts > 0
            ? `${strategy} · ${passed}/${total} · ${conflicts} 冲突`
            : `${strategy} · ${passed}/${total} 通过`,
        tone: !ok ? "danger" : conflicts > 0 ? "warn" : "ok",
        title: String(out.summary || out.reason || "多分支仲裁结果"),
      };
    }
    return {
      id: "harness.arbitrate_badge",
      label: `仲裁: ${strategy}`,
      tone: "muted",
      title: `多分支汇总仲裁策略: ${strategy}`,
    };
  },
});

registerNodeDecoration({
  id: "harness.todo_board_badge",
  order: 27,
  resolve: (ctx) => {
    if (ctx.action !== "harness.todo") return null;
    const out = ctx.latestOutput;
    if (out && typeof out.count === "number") {
      const done = Number(out.summary?.done ?? 0);
      const ready = Number(out.ready_count ?? 0);
      const blocked = Number(out.summary?.blocked ?? 0);
      return {
        id: "harness.todo_board_badge",
        label: `Todo ${done}/${out.count}${ready > 0 ? ` · ${ready} 可认领` : ""}${blocked > 0 ? ` · ${blocked} 阻塞` : ""}`,
        tone: done === out.count && out.count > 0 ? "ok" : blocked > 0 ? "warn" : "info",
        title: `完成 ${done} / 总计 ${out.count}，可认领 ${ready}，阻塞 ${blocked}`,
      };
    }
    const mode = String(ctx.params?.mode || "list");
    return {
      id: "harness.todo_board_badge",
      label: `任务板: ${mode}`,
      tone: "muted",
      title: `可认领任务板模式: ${mode}`,
    };
  },
});
