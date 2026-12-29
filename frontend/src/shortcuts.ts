export interface ShortcutConfig {
  quickAdd: string;
  save: string;
  undo: string;
  redo: string;
  toggleExplorer: string;
  deleteNode: string;
  flowSettings: string;
  flipHorizontal: string;
  flipVertical: string;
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
  flowSettings: "Mod+,",
  flipHorizontal: "Shift+H",
  flipVertical: "Shift+V",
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
    id: "deleteNode",
    label: "删除选中节点",
    description: "移除当前画布上选中的节点及其连线",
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
