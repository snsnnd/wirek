import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown } from "lucide-react";

export interface SelectOption {
  value: string;
  label: React.ReactNode;
  disabled?: boolean;
}

export interface SelectProps {
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  title?: string;
  className?: string;
  disabled?: boolean;
  ariaLabel?: string;
  placeholder?: string;
  menuMinWidth?: number;
}

/**
 * 统一风格的自定义下拉框：支持键盘导航、Portal 防止被容器裁剪、选中态高亮。
 */
export const Select: React.FC<SelectProps> = ({
  value,
  onChange,
  options,
  title,
  className = "",
  disabled = false,
  ariaLabel,
  placeholder = "请选择",
  menuMinWidth = 180,
}) => {
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState(-1);
  const [pos, setPos] = useState<{
    left: number;
    top: number;
    width: number;
    maxHeight: number;
  } | null>(null);

  const selectedIdx = useMemo(
    () => options.findIndex((o) => o.value === value),
    [options, value]
  );
  const selected = selectedIdx >= 0 ? options[selectedIdx] : null;
  const selectedLabel = selected ? selected.label : value || placeholder;
  const fullWidth = /\bw-full\b/.test(className);

  const updatePos = useCallback(() => {
    const r = btnRef.current?.getBoundingClientRect();
    if (!r) return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const width = Math.min(
      Math.max(r.width, menuMinWidth),
      Math.max(160, vw - 16)
    );
    const desiredHeight = Math.min(300, Math.max(96, options.length * 32 + 10));
    const spaceBelow = vh - r.bottom - 8;
    const spaceAbove = r.top - 8;
    const openAbove = spaceBelow < desiredHeight && spaceAbove > spaceBelow;
    const maxHeight = Math.max(80, Math.min(300, openAbove ? spaceAbove : spaceBelow));
    const top = openAbove
      ? Math.max(8, r.top - Math.min(desiredHeight, maxHeight) - 4)
      : Math.min(vh - 8 - Math.min(desiredHeight, maxHeight), r.bottom + 4);
    const left = Math.min(Math.max(8, r.left), Math.max(8, vw - width - 8));
    setPos({ left, top, width, maxHeight });
  }, [menuMinWidth, options.length]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (btnRef.current?.contains(t) || menuRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onScroll = (e: Event) => {
      const t = e.target as Node | null;
      if (menuRef.current && t && menuRef.current.contains(t)) return;
      setOpen(false);
    };
    const onResize = () => setOpen(false);
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
    };
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    updatePos();
    if (selectedIdx >= 0) {
      setActiveIdx(selectedIdx);
    } else {
      const firstEnabled = options.findIndex((o) => !o.disabled);
      setActiveIdx(firstEnabled >= 0 ? firstEnabled : 0);
    }
  }, [open, options, selectedIdx, updatePos]);

  useEffect(() => {
    if (!open) return;
    const el = menuRef.current?.querySelector<HTMLElement>(
      `[data-option-index="${activeIdx}"]`
    );
    el?.scrollIntoView({ block: "nearest" });
  }, [open, activeIdx]);

  const commit = (opt: SelectOption | undefined) => {
    if (!opt || opt.disabled) return;
    onChange(opt.value);
    setOpen(false);
    btnRef.current?.focus();
  };

  const moveActive = (delta: number) => {
    if (options.length === 0) return;
    let idx = activeIdx;
    for (let step = 0; step < options.length; step++) {
      idx = (idx + delta + options.length) % options.length;
      if (!options[idx]?.disabled) {
        setActiveIdx(idx);
        return;
      }
    }
  };

  const onButtonKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (!open) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        updatePos();
        setOpen(true);
      }
      return;
    }
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
      return;
    }
    if (e.key === "Tab") {
      setOpen(false);
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      moveActive(1);
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      moveActive(-1);
      return;
    }
    if (e.key === "Home") {
      e.preventDefault();
      const first = options.findIndex((o) => !o.disabled);
      if (first >= 0) setActiveIdx(first);
      return;
    }
    if (e.key === "End") {
      e.preventDefault();
      for (let i = options.length - 1; i >= 0; i--) {
        if (!options[i]?.disabled) {
          setActiveIdx(i);
          break;
        }
      }
      return;
    }
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (open) commit(options[activeIdx] ?? options[selectedIdx]);
    }
  };

  const buttonClassName = `${className} ${
    fullWidth ? "" : "relative"
  } cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 truncate`;

  return (
    <div className={`relative ${fullWidth ? "w-full" : "inline-block"}`}>
      <button
        ref={btnRef}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel || title}
        title={title}
        disabled={disabled}
        onClick={() => {
          if (disabled) return;
          if (!open) updatePos();
          setOpen((v) => !v);
        }}
        onKeyDown={onButtonKeyDown}
        style={{ paddingRight: 28 }}
        className={buttonClassName}
      >
        <span className="block truncate">{selectedLabel}</span>
        <ChevronDown
          className={`pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-zinc-400 transition-transform duration-150 ${
            open ? "rotate-180 text-indigo-500" : ""
          }`}
        />
      </button>
      {open &&
        pos &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            style={{
              position: "fixed",
              left: pos.left,
              top: pos.top,
              width: pos.width,
              maxHeight: pos.maxHeight,
              zIndex: 1300,
            }}
            className="overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1 text-xs"
            onMouseDown={(e) => e.preventDefault()}
          >
            {options.length === 0 ? (
              <div className="px-3 py-2 text-zinc-400">无可选项</div>
            ) : (
              options.map((opt, idx) => {
                const isSelected = opt.value === value;
                const isActive = idx === activeIdx;
                return (
                  <button
                    key={`${opt.value}::${idx}`}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    disabled={opt.disabled}
                    data-option-index={idx}
                    onMouseEnter={() => {
                      if (!opt.disabled) setActiveIdx(idx);
                    }}
                    onClick={() => commit(opt)}
                    className={`w-full px-2.5 py-1.5 text-left flex items-center gap-2 transition-colors ${
                      opt.disabled
                        ? "opacity-40 cursor-not-allowed"
                        : isActive
                        ? "bg-indigo-50 text-indigo-700"
                        : isSelected
                        ? "bg-zinc-50 text-zinc-900"
                        : "text-zinc-700"
                    }`}
                  >
                    <span className="w-3.5 shrink-0 flex items-center justify-center">
                      {isSelected && <Check className="w-3.5 h-3.5 text-indigo-600" />}
                    </span>
                    <span className="min-w-0 flex-1 truncate">{opt.label}</span>
                  </button>
                );
              })
            )}
          </div>,
          document.body
        )}
    </div>
  );
};
