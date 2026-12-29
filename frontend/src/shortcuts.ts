export interface ShortcutConfig {
  quickAdd: string;
  save: string;
  undo: string;
  redo: string;
  toggleExplorer: string;
  deleteNode: string;
  duplicateNode: string;
  flowSettings: string;
  flipHorizontal: string;
  flipVertical: string;
  flipCanvasHorizontal: string;
  flipCanvasVertical: string;
  runFlow: string;
  stopRun: string;
  autoLayout: string;
  fitView: string;
  toggleOutput: string;
}

export interface ShortcutMeta {
  id: keyof ShortcutConfig;
  label: string;
  description: string;
}

export const DEFAULT_SHORTCUTS: ShortcutConfig = {
  quickAdd: "/",
  save: "Mod+S",
  undo: "Mod+Z",
  redo: "Mod+Shift+Z",
  toggleExplorer: "Mod+B",
  deleteNode: "Delete",
  duplicateNode: "Mod+D",
  flowSettings: "Mod+,",
  flipHorizontal: "Shift+H",
  flipVertical: "Shift+V",
  flipCanvasHorizontal: "Mod+Shift+H",
  flipCanvasVertical: "Mod+Shift+V",
  runFlow: "Mod+Enter",
  stopRun: "Mod+.",
  autoLayout: "Mod+Shift+L",
  fitView: "Shift+F",
  toggleOutput: "Mod+`",
};

export const SHORTCUT_ITEMS: ShortcutMeta[] = [
  {
    id: "quickAdd",
    label: "快速添加积木 / 子流程",
    description: "在画布光标附近弹出积木与子流程搜索框（画布空白处双击也可唤出）",
  },
  {
    id: "save",
    label: "保存当前文件",
    description: "保存当前打开的流程、脚本或环境配置文件",
  },
  {
    id: "undo",
    label: "画布撤销",
    description: "撤销上一次节点移动、连线或增删操作",
  },
  {
    id: "redo",
    label: "画布重做",
    description: "恢复已撤销的画布编辑操作",
  },
  {
    id: "toggleExplorer",
    label: "折叠 / 展开目录树",
    description: "切换左侧资源管理器显隐，获得纯净全画布视野",
  },
  {
    id: "runFlow",
    label: "运行当前流程",
    description: "立即运行当前流程（等同于右上角「运行」按钮）",
  },
  {
    id: "stopRun",
    label: "停止当前运行",
    description: "运行过程中停止当前任务（等同于右上角「停止」按钮）",
  },
  {
    id: "deleteNode",
    label: "删除选中节点 / 连线",
    description: "移除当前画布上选中的节点及其连线；若选中连线则删除该连线",
  },
  {
    id: "duplicateNode",
    label: "复制选中节点",
    description: "复制当前选中的节点及其参数",
  },
  {
    id: "autoLayout",
    label: "自动整理布局",
    description: "使用 ELK 重新整理当前画布节点布局",
  },
  {
    id: "fitView",
    label: "适应画布（居中显示全部节点）",
    description: "缩放并平移画布，使所有节点完整显示在视野中",
  },
  {
    id: "flowSettings",
    label: "流程设置（模式 / 数据表 / 变量）",
    description: "快速打开或收起当前流程的运行模式、数据表与变量设置面板",
  },
  {
    id: "flipHorizontal",
    label: "水平翻转选中节点",
    description: "仅翻转选中节点自身的输入/输出端口方向，节点位置保持不变",
  },
  {
    id: "flipVertical",
    label: "垂直翻转选中节点",
    description: "仅翻转选中节点自身的能力/钩子端口上下位置，节点位置保持不变",
  },
  {
    id: "flipCanvasHorizontal",
    label: "水平翻转画布",
    description: "镜像全部节点坐标与端口方向，在从左到右 / 从右到左之间切换",
  },
  {
    id: "flipCanvasVertical",
    label: "垂直翻转画布",
    description: "上下镜像全部节点与端口，将能力/钩子端口镜像到底部",
  },
  {
    id: "toggleOutput",
    label: "切换底部执行输出面板",
    description: "展开或收起底部执行输出面板，并切换到资源管理器视图",
  },
];

const STORAGE_KEY = "wirek.studio.shortcuts.v1";

export function loadShortcuts(): ShortcutConfig {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SHORTCUTS };
    const parsed = JSON.parse(raw);
    return { ...DEFAULT_SHORTCUTS, ...(parsed || {}) };
  } catch {
    return { ...DEFAULT_SHORTCUTS };
  }
}

export function saveShortcuts(cfg: ShortcutConfig): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
  } catch {
    // ignore storage errors
  }
}

function normalizeKey(key: string): string {
  if (key === " ") return "Space";
  if (key.length === 1) return key.toUpperCase();
  return key;
}

export function eventToShortcut(e: KeyboardEvent): string | null {
  const k = e.key;
  if (["Control", "Meta", "Shift", "Alt"].includes(k)) return null;
  const parts: string[] = [];
  if (e.ctrlKey || e.metaKey) parts.push("Mod");
  if (e.shiftKey && !(k.length === 1 && !/[a-zA-Z]/.test(k))) parts.push("Shift");
  if (e.altKey) parts.push("Alt");
  parts.push(normalizeKey(k));
  return parts.join("+");
}

export function matchesShortcut(e: KeyboardEvent, binding: string): boolean {
  if (!binding) return false;
  const tokens = binding.split("+").filter(Boolean);
  const keyToken = tokens[tokens.length - 1];
  const needMod = tokens.includes("Mod");
  const needShift = tokens.includes("Shift");
  const needAlt = tokens.includes("Alt");

  const hasMod = e.ctrlKey || e.metaKey;
  if (needMod !== hasMod) return false;
  if (needAlt !== e.altKey) return false;

  const actualKey = normalizeKey(e.key);
  // For single punctuation like "/" or "?" don't over-strictly reject shift if key itself matches
  if (keyToken.length === 1 && !/[A-Z0-9]/.test(keyToken)) {
    return e.key === keyToken;
  }
  if (needShift !== e.shiftKey) return false;
  return actualKey.toLowerCase() === keyToken.toLowerCase();
}

export function formatShortcut(binding: string): string {
  if (!binding) return "未绑定";
  const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/i.test(navigator.platform || "");
  return binding
    .split("+")
    .map((part) => {
      if (part === "Mod") return isMac ? "⌘" : "Ctrl";
      if (part === "Shift") return isMac ? "⇧" : "Shift";
      if (part === "Alt") return isMac ? "⌥" : "Alt";
      if (part === "Delete") return "Del";
      return part;
    })
    .join(" + ");
}
