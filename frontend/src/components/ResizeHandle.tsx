import React, { useCallback } from "react";

export interface ResizeHandleProps {
  direction: "horizontal" | "vertical";
  /** For horizontal: +1 means dragging right increases size (left sidebar), -1 means dragging left increases size (right inspector).
   *  For vertical: -1 means dragging up increases size (bottom panel), +1 means dragging down increases size. */
  invert?: boolean;
  value: number;
  min: number;
  max: number;
  onChange: (next: number) => void;
}

export const ResizeHandle: React.FC<ResizeHandleProps> = ({
  direction,
  invert = false,
  value,
  min,
  max,
  onChange,
}) => {
  const onPointerDown = useCallback(
    (e: React.PointerEvent) => {
      e.preventDefault();
      const startCoord = direction === "horizontal" ? e.clientX : e.clientY;
      const startVal = value;
      const sign = invert ? -1 : 1;

      const prevCursor = document.body.style.cursor;
      const prevSelect = document.body.style.userSelect;
      document.body.style.cursor = direction === "horizontal" ? "col-resize" : "row-resize";
      document.body.style.userSelect = "none";

      const onMove = (ev: PointerEvent) => {
        const cur = direction === "horizontal" ? ev.clientX : ev.clientY;
        const delta = (cur - startCoord) * sign;
        const clamped = Math.max(min, Math.min(max, Math.round(startVal + delta)));
        onChange(clamped);
      };

      const onUp = () => {
        document.body.style.cursor = prevCursor;
        document.body.style.userSelect = prevSelect;
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [direction, invert, value, min, max, onChange]
  );

  if (direction === "horizontal") {
    return (
      <div
        role="separator"
        aria-orientation="vertical"
        onPointerDown={onPointerDown}
        className="w-1 shrink-0 cursor-col-resize relative group bg-zinc-200/80 hover:bg-indigo-400 active:bg-indigo-500 transition-colors z-20"
      >
        <div className="absolute inset-y-0 -left-1 -right-1" />
      </div>
    );
  }

  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      onPointerDown={onPointerDown}
      className="h-1 shrink-0 cursor-row-resize relative group bg-zinc-200/80 hover:bg-indigo-400 active:bg-indigo-500 transition-colors z-20"
    >
      <div className="absolute inset-x-0 -top-1 -bottom-1" />
    </div>
  );
};
