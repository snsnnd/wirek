export type PortPosition = "left" | "right" | "top" | "bottom";
export type PortTone = "default" | "emerald" | "rose" | "indigo" | "amber" | "violet" | "sky";

export interface PortSpec {
  port: string;
  label: string;
  position: PortPosition;
  tone: PortTone;
  dashed?: boolean;
  description?: string;
}

const _portRegistry = new Map<string, PortSpec>();

const DEFAULT_PORT_SPECS: PortSpec[] = [
  { port: "in", label: "输入", position: "left", tone: "default", dashed: false },
  { port: "out", label: "输出", position: "right", tone: "default", dashed: false },
  { port: "pass", label: "通过", position: "right", tone: "emerald", dashed: false },
  { port: "fail", label: "失败", position: "right", tone: "rose", dashed: false },
  { port: "true", label: "是", position: "right", tone: "emerald", dashed: false },
  { port: "false", label: "否", position: "right", tone: "rose", dashed: false },
  { port: "error", label: "异常", position: "right", tone: "rose", dashed: true },
  { port: "body", label: "循环体", position: "right", tone: "indigo", dashed: false },
  { port: "done", label: "结束", position: "right", tone: "amber", dashed: false },
  { port: "confirm", label: "确认", position: "right", tone: "emerald", dashed: false },
  { port: "reject", label: "拒绝", position: "right", tone: "rose", dashed: false },
];

for (const spec of DEFAULT_PORT_SPECS) {
  _portRegistry.set(spec.port, spec);
}

export function registerPortSpec(spec: PortSpec): void {
  const key = String(spec.port || "").trim();
  if (!key) return;
  _portRegistry.set(key, {
    port: key,
    label: spec.label || key,
    position: spec.position || "right",
    tone: spec.tone || "default",
    dashed: Boolean(spec.dashed),
    description: spec.description || "",
  });
}

export function syncPortSpecsFromMeta(specs?: Record<string, Partial<PortSpec>> | null): void {
  if (!specs || typeof specs !== "object") return;
  for (const [key, raw] of Object.entries(specs)) {
    if (!raw || typeof raw !== "object") continue;
    registerPortSpec({
      port: raw.port || key,
      label: raw.label || key,
      position: (raw.position as PortPosition) || "right",
      tone: (raw.tone as PortTone) || "default",
      dashed: Boolean(raw.dashed),
      description: raw.description || "",
    });
  }
}

export function getPortSpec(port: string): PortSpec {
  return (
    _portRegistry.get(port) || {
      port,
      label: port,
      position: "right",
      tone: "default",
      dashed: false,
    }
  );
}

export function listPortSpecs(): PortSpec[] {
  return Array.from(_portRegistry.values());
}

const TONE_BADGE_MAP: Record<PortTone, { idle: string; active: string; counted: string; dot: string; topPill: string }> = {
  default: {
    idle: "bg-white/95 text-zinc-600 border-zinc-200/90",
    active: "bg-blue-600 text-white border-blue-700 shadow-sm animate-pulse",
    counted: "bg-zinc-100 text-zinc-800 border-zinc-300 font-semibold",
    dot: "!bg-slate-400",
    topPill: "bg-zinc-50 text-zinc-700 border-zinc-200/90",
  },
  emerald: {
    idle: "bg-emerald-50/95 text-emerald-700 border-emerald-200/90",
    active: "bg-emerald-600 text-white border-emerald-700 shadow-sm animate-pulse",
    counted: "bg-emerald-100/95 text-emerald-800 border-emerald-300 font-semibold",
    dot: "!bg-emerald-500",
    topPill: "bg-emerald-50 text-emerald-700 border-emerald-200/90",
  },
  rose: {
    idle: "bg-rose-50/95 text-rose-700 border-rose-200/90",
    active: "bg-rose-600 text-white border-rose-700 shadow-sm animate-pulse",
    counted: "bg-rose-100/95 text-rose-800 border-rose-300 font-semibold",
    dot: "!bg-rose-500",
    topPill: "bg-rose-50 text-rose-700 border-rose-200/90",
  },
  indigo: {
    idle: "bg-indigo-50/95 text-indigo-700 border-indigo-200/90",
    active: "bg-indigo-600 text-white border-indigo-700 shadow-sm animate-pulse",
    counted: "bg-indigo-100/95 text-indigo-800 border-indigo-300 font-semibold",
    dot: "!bg-indigo-500",
    topPill: "bg-indigo-50 text-indigo-700 border-indigo-200/90",
  },
  amber: {
    idle: "bg-amber-50/95 text-amber-700 border-amber-200/90",
    active: "bg-amber-500 text-white border-amber-600 shadow-sm animate-pulse",
    counted: "bg-amber-100/95 text-amber-800 border-amber-300 font-semibold",
    dot: "!bg-amber-500",
    topPill: "bg-amber-50 text-amber-700 border-amber-200/90",
  },
  violet: {
    idle: "bg-violet-50/95 text-violet-700 border-violet-200/90",
    active: "bg-violet-600 text-white border-violet-700 shadow-sm animate-pulse",
    counted: "bg-violet-100/95 text-violet-800 border-violet-300 font-semibold",
    dot: "!bg-violet-500",
    topPill: "bg-violet-50 text-violet-700 border-violet-200/90",
  },
  sky: {
    idle: "bg-sky-50/95 text-sky-700 border-sky-200/90",
    active: "bg-sky-600 text-white border-sky-700 shadow-sm animate-pulse",
    counted: "bg-sky-100/95 text-sky-800 border-sky-300 font-semibold",
    dot: "!bg-sky-500",
    topPill: "bg-sky-50 text-sky-700 border-sky-200/90",
  },
};

export function getPortBadgeClasses(
  port: string,
  selected?: boolean,
  isLiveActive?: boolean,
  callCount?: number
): string {
  const spec = getPortSpec(port);
  const styles = TONE_BADGE_MAP[spec.tone] || TONE_BADGE_MAP.default;
  if (isLiveActive) return styles.active;
  if (selected) return "bg-indigo-50 text-indigo-700 border-indigo-300";
  if (callCount && callCount > 0) return styles.counted;
  return styles.idle;
}

export function getPortTopStyle(port: string): { dotClass: string; pillClass: string; label: string } {
  const spec = getPortSpec(port);
  const styles = TONE_BADGE_MAP[spec.tone] || TONE_BADGE_MAP.default;
  return {
    dotClass: styles.dot,
    pillClass: styles.topPill,
    label: spec.label,
  };
}
