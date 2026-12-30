import React, { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  Image as ImageIcon,
  Maximize2,
  MessageSquareText,
  RotateCcw,
  Wrench,
  X,
} from "lucide-react";
import {
  AgentActionsView,
  AgentReplyView,
  HarnessContextOutputView,
  LiveWorkingBanner,
  WorkspaceFileOutputView,
  isAgentOutput,
  isContextOutput,
  isWorkspaceFileOutput,
} from "./AgentOutputPanel";
import { OutputViewSpec, OutputViewsRenderer } from "../registries/viewRegistry";

export interface ChartSpec {
  title?: string;
  subtitle?: string;
  summary?: string;
  type?: "waveform" | "line" | "bar" | string;
  x?: Array<string | number>;
  labels?: Array<string | number>;
  x_label?: string;
  unit?: string;
  limit_max?: number | null;
  limit_min?: number | null;
  series?: Array<{
    name?: string;
    x?: Array<string | number>;
    values?: number[];
    data?: number[];
    color?: string;
  }>;
  values?: number[];
}

export interface ResolvedImage {
  src: string;
  name: string;
  width?: number;
  height?: number;
  size?: number;
  contentType?: string;
}

interface StructuredOutputViewProps {
  value: any;
  saveAs?: string;
  metrics?: Record<string, any>;
  charts?: ChartSpec[];
  views?: OutputViewSpec[];
  attachments?: any[];
  meta?: Record<string, any>;
  savedFileUrls?: Record<string, string>;
  error?: string;
  branch?: string;
  onCopied?: (text: string) => void;
  tokenPinned?: boolean;
  onTogglePinToken?: () => void;
  isRunning?: boolean;
  nodeLabel?: string;
  templatePrompt?: string;
  onSendFollowUp?: (text: string) => void;
  onResetSession?: () => void;
  /** Compact popup mode: for agent/model nodes show only the core reply without metadata chrome. */
  compact?: boolean;
}

const WAVE_COLORS = ["#4f46e5", "#10b981", "#f59e0b", "#ec4899", "#06b6d4", "#8b5cf6"];

function isNumArray(arr: any): arr is number[] {
  return (
    Array.isArray(arr) &&
    arr.length >= 2 &&
    arr.every((v) => typeof v === "number" && Number.isFinite(v))
  );
}

function normalizeCharts(
  explicitCharts?: ChartSpec[],
  value?: any
): { charts: ChartSpec[]; isExplicit: boolean } {
  if (Array.isArray(explicitCharts) && explicitCharts.length > 0) {
    const valid = explicitCharts.filter((c) => c && typeof c === "object");
    if (valid.length > 0) return { charts: valid, isExplicit: true };
  }

  if (isNumArray(value)) {
    return {
      charts: [
        {
          title: "信号波形",
          type: "waveform",
          labels: value.map((_, i) => String(i)),
          series: [{ name: "CH1", values: value }],
        },
      ],
      isExplicit: false,
    };
  }

  if (
    Array.isArray(value) &&
    value.length >= 2 &&
    value.every((v) => v && typeof v === "object" && !Array.isArray(v))
  ) {
    const sample = value[0] as Record<string, any>;
    const keys = Object.keys(sample);
    const numKeys = keys.filter((k) =>
      value.every((row: any) => typeof row[k] === "number" && Number.isFinite(row[k]))
    );
    const labelKey = keys.find((k) => !numKeys.includes(k));
    if (numKeys.length > 0) {
      const labels = value.map((row: any, i: number) =>
        labelKey ? String(row[labelKey]) : String(i)
      );
      return {
        charts: [
          {
            title: "多通道波形",
            type: "waveform",
            labels,
            series: numKeys.slice(0, 6).map((nk) => ({
              name: nk,
              values: value.map((row: any) => Number(row[nk])),
            })),
          },
        ],
        isExplicit: false,
      };
    }
  }

  if (value && typeof value === "object" && !Array.isArray(value)) {
    const entries = Object.entries(value);
    const xEntry = entries.find(
      ([k, v]) =>
        /^(x|t|time|ts|timestamps|frames|labels)$/i.test(k) &&
        Array.isArray(v) &&
        v.length >= 2
    );
    const channelEntries = entries.filter(
      ([k, v]) => k !== xEntry?.[0] && isNumArray(v)
    ) as Array<[string, number[]]>;
    if (channelEntries.length > 0) {
      const maxLen = Math.max(...channelEntries.map(([, v]) => v.length));
      const labels = xEntry
        ? (xEntry[1] as Array<string | number>).map(String)
        : Array.from({ length: maxLen }, (_, i) => String(i));
      return {
        charts: [
          {
            title: "多通道波形",
            type: "waveform",
            labels,
            series: channelEntries.slice(0, 6).map(([name, vals]) => ({
              name,
              values: vals,
            })),
          },
        ],
        isExplicit: false,
      };
    }
  }

  return { charts: [], isExplicit: false };
}

function fmtNum(v: number): string {
  if (!Number.isFinite(v)) return "-";
  if (Math.abs(v) >= 1000) return v.toFixed(0);
  if (Number.isInteger(v)) return String(v);
  return Math.abs(v) < 1 ? v.toFixed(3) : v.toFixed(2);
}

const WaveformCore: React.FC<{
  spec: ChartSpec;
  large?: boolean;
  onExpand?: () => void;
  onClose?: () => void;
}> = ({ spec, large = false, onExpand, onClose }) => {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [hiddenChannels, setHiddenChannels] = useState<Record<string, boolean>>({});
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const allSeries = useMemo(() => {
    if (Array.isArray(spec.series) && spec.series.length > 0) {
      return spec.series.map((s, idx) => ({
        name: s.name || `CH${idx + 1}`,
        values: (s.values || s.data || []).map(Number).filter((n) => Number.isFinite(n)),
        x: Array.isArray(s.x) ? s.x.map(String) : undefined,
        color: s.color || WAVE_COLORS[idx % WAVE_COLORS.length],
      }));
    }
    if (Array.isArray(spec.values) && spec.values.length > 0) {
      return [
        {
          name: spec.title || "CH1",
          values: spec.values.map(Number).filter((n) => Number.isFinite(n)),
          x: undefined,
          color: WAVE_COLORS[0],
        },
      ];
    }
    return [];
  }, [spec]);

  const visibleSeries = useMemo(
    () => allSeries.filter((s) => !hiddenChannels[s.name] && s.values.length > 0),
    [allSeries, hiddenChannels]
  );

  const activeSeries = visibleSeries.length > 0 ? visibleSeries : allSeries;
  const maxLen = useMemo(
    () => Math.max(...activeSeries.map((s) => s.values.length), 1),
    [activeSeries]
  );

  const [viewRange, setViewRange] = useState<[number, number]>([0, Math.max(0, maxLen - 1)]);
  const dragRef = useRef<{
    startClientX: number;
    startRange: [number, number];
    plotPxW: number;
  } | null>(null);
  const [isDragging, setIsDragging] = useState(false);

  useEffect(() => {
    setViewRange([0, Math.max(0, maxLen - 1)]);
  }, [maxLen, spec]);

  const vStart = Math.max(0, Math.min(viewRange[0], Math.max(0, maxLen - 2)));
  const vEnd = Math.max(vStart + 1, Math.min(viewRange[1], maxLen - 1));
  const isZoomed = maxLen > 2 && (vStart > 0 || vEnd < maxLen - 1);
  const zoomRatio = maxLen > 1 ? (maxLen - 1) / Math.max(1, vEnd - vStart) : 1;

  // Non-passive wheel zoom around cursor X
  useEffect(() => {
    const el = svgRef.current;
    if (!el || maxLen <= 3) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const rect = el.getBoundingClientRect();
      const W = large ? 760 : 280;
      const padL = large ? 48 : 38;
      const padR = 12;
      const plotW = W - padL - padR;
      const relX = ((e.clientX - rect.left) / Math.max(1, rect.width)) * W;
      const norm = Math.max(0, Math.min(1, (relX - padL) / plotW));

      setViewRange(([curS, curE]) => {
        const span = Math.max(1, curE - curS);
        const factor = e.deltaY < 0 ? 0.78 : 1.28;
        const minSpan = Math.min(3, maxLen - 1);
        const nextSpan = Math.max(minSpan, Math.min(maxLen - 1, span * factor));
        const anchor = curS + norm * span;
        let nextS = anchor - norm * nextSpan;
        let nextE = nextS + nextSpan;
        if (nextS < 0) {
          nextE -= nextS;
          nextS = 0;
        }
        if (nextE > maxLen - 1) {
          nextS -= nextE - (maxLen - 1);
          nextE = maxLen - 1;
        }
        nextS = Math.max(0, Math.round(nextS));
        nextE = Math.min(maxLen - 1, Math.max(nextS + 1, Math.round(nextE)));
        return [nextS, nextE];
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [maxLen, large]);

  const allWindowVals = activeSeries.flatMap((s) =>
    s.values.slice(vStart, Math.min(s.values.length, vEnd + 1))
  );
  if (allWindowVals.length === 0) return null;

  const labels = (
    spec.labels ||
    spec.x ||
    activeSeries.find((s) => s.x && s.x.length > 0)?.x ||
    []
  ).map(String);

  let rawMin = Math.min(...allWindowVals);
  let rawMax = Math.max(...allWindowVals);
  if (typeof spec.limit_max === "number" && Number.isFinite(spec.limit_max)) {
    rawMax = Math.max(rawMax, spec.limit_max);
  }
  if (typeof spec.limit_min === "number" && Number.isFinite(spec.limit_min)) {
    rawMin = Math.min(rawMin, spec.limit_min);
  }
  const padSpan =
    rawMax === rawMin ? Math.max(Math.abs(rawMax) * 0.1, 1) : (rawMax - rawMin) * 0.08;
  const yMin = rawMin - padSpan;
  const yMax = rawMax + padSpan;
  const ySpan = yMax - yMin || 1;

  const W = large ? 760 : 280;
  const H = large ? 310 : 148;
  const padL = large ? 48 : 38;
  const padR = 12;
  const padT = large ? 16 : 12;
  const padB = large ? 28 : 22;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const visSpan = Math.max(1, vEnd - vStart);

  const toY = (v: number) => padT + plotH - ((v - yMin) / ySpan) * plotH;
  const toX = (globalIdx: number) => padL + ((globalIdx - vStart) / visSpan) * plotW;

  const toggleChannel = (name: string) => {
    setHiddenChannels((prev) => {
      const next = { ...prev, [name]: !prev[name] };
      if (allSeries.every((s) => next[s.name])) return prev;
      return next;
    });
  };

  const handleMouseDown = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!isZoomed) return;
    e.preventDefault();
    const rect = e.currentTarget.getBoundingClientRect();
    dragRef.current = {
      startClientX: e.clientX,
      startRange: [vStart, vEnd],
      plotPxW: Math.max(1, rect.width * (plotW / W)),
    };
    setIsDragging(true);
  };

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    if (dragRef.current) {
      const { startClientX, startRange, plotPxW } = dragRef.current;
      const span = startRange[1] - startRange[0];
      const deltaIdx = Math.round(((startClientX - e.clientX) / plotPxW) * span);
      let nextS = startRange[0] + deltaIdx;
      let nextE = startRange[1] + deltaIdx;
      if (nextS < 0) {
        nextE -= nextS;
        nextS = 0;
      }
      if (nextE > maxLen - 1) {
        nextS -= nextE - (maxLen - 1);
        nextE = maxLen - 1;
      }
      setViewRange([Math.max(0, nextS), Math.min(maxLen - 1, nextE)]);
      return;
    }
    if (maxLen <= 1) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = ((e.clientX - rect.left) / Math.max(1, rect.width)) * W;
    const norm = Math.max(0, Math.min(1, (relX - padL) / plotW));
    const idx = Math.round(vStart + norm * visSpan);
    setHoverIdx(Math.max(vStart, Math.min(vEnd, idx)));
  };

  const endDrag = () => {
    dragRef.current = null;
    setIsDragging(false);
  };

  const primary = activeSeries[0];
  const primaryWin = primary.values.slice(vStart, Math.min(primary.values.length, vEnd + 1));
  const pMin = Math.min(...primaryWin);
  const pMax = Math.max(...primaryWin);
  const pAvg = primaryWin.reduce((a, b) => a + b, 0) / Math.max(1, primaryWin.length);
  const pVpp = pMax - pMin;

  const gradPrefix = large ? "waveL" : "waveS";

  return (
    <div
      className={
        large
          ? "space-y-2.5"
          : "bg-white border border-zinc-200/80 rounded-lg p-2.5 space-y-1.5"
      }
    >
      {/* Header + Channel Toggles + Zoom Reset + Expand/Close */}
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0 flex items-center gap-1.5">
          <div className={`${large ? "text-sm" : "text-[11px]"} font-semibold text-zinc-800 truncate`}>
            {spec.title || "信号波形"}
            {spec.unit ? (
              <span className="text-zinc-400 font-normal ml-1">({spec.unit})</span>
            ) : null}
          </div>
          {isZoomed && (
            <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-600 text-[9.5px] font-mono shrink-0">
              {zoomRatio.toFixed(1)}×
            </span>
          )}
        </div>

        <div className="flex items-center gap-1 flex-wrap justify-end shrink-0">
          {allSeries.map((s) => {
            const hidden = Boolean(hiddenChannels[s.name]);
            return (
              <button
                key={s.name}
                type="button"
                onClick={() => toggleChannel(s.name)}
                title={hidden ? "点击显示通道" : "点击隐藏通道"}
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[9.5px] font-mono transition-opacity ${
                  hidden
                    ? "opacity-35 border-zinc-200 text-zinc-400 line-through"
                    : "border-zinc-200/80 bg-zinc-50 text-zinc-700 hover:bg-zinc-100"
                }`}
              >
                <span className="w-2 h-0.5 rounded-full" style={{ backgroundColor: s.color }} />
                {s.name}
              </button>
            );
          })}
          {isZoomed && (
            <button
              type="button"
              onClick={() => setViewRange([0, Math.max(0, maxLen - 1)])}
              title="重置时间轴缩放"
              className="p-1 rounded border border-zinc-200/80 bg-white text-zinc-500 hover:text-zinc-800 hover:bg-zinc-50"
            >
              <RotateCcw className="w-3 h-3" />
            </button>
          )}
          {onExpand && (
            <button
              type="button"
              onClick={onExpand}
              title="放大弹窗查看波形"
              className="p-1 rounded border border-zinc-200/80 bg-white text-zinc-500 hover:text-zinc-800 hover:bg-zinc-50"
            >
              <Maximize2 className="w-3 h-3" />
            </button>
          )}
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="关闭 (Esc)"
              className="p-1 rounded border border-zinc-200/80 bg-white text-zinc-500 hover:text-zinc-800 hover:bg-zinc-50"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Light Crosshair Readout Bar (consistent with Zinc light theme, fixed height -> zero jump) */}
      <div className="px-2 py-1 rounded-md bg-zinc-50 border border-zinc-200/80 text-[10px] font-mono text-zinc-600 flex items-center justify-between gap-2 min-h-[24px]">
        {hoverIdx !== null ? (
          <div className="flex items-center gap-2.5 flex-wrap">
            <span className="text-zinc-400">
              {spec.x_label || "t"}={labels[hoverIdx] ?? hoverIdx}
            </span>
            {activeSeries.map((s) => {
              const v = s.values[Math.min(hoverIdx, s.values.length - 1)];
              return (
                <span key={s.name} className="inline-flex items-center gap-1">
                  <span
                    className="w-1.5 h-1.5 rounded-full"
                    style={{ backgroundColor: s.color }}
                  />
                  <span className="text-zinc-500">{s.name}:</span>
                  <span className="font-semibold text-zinc-900">{fmtNum(v)}</span>
                </span>
              );
            })}
          </div>
        ) : (
          <span className="text-zinc-400 text-[9.5px]">
            {isZoomed
              ? `窗口 ${labels[vStart] ?? vStart} ~ ${labels[vEnd] ?? vEnd} · 拖拽平移 / 滚轮缩放`
              : "悬停读数 · 滚轮缩放时间轴 · 缩放后可拖拽平移"}
          </span>
        )}
      </div>

      {/* Oscilloscope-style Interactive SVG Waveform */}
      <svg
        ref={svgRef}
        viewBox={`0 0 ${W} ${H}`}
        className={`w-full h-auto block select-none ${
          isDragging ? "cursor-grabbing" : isZoomed ? "cursor-grab" : "cursor-crosshair"
        }`}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={endDrag}
        onMouseLeave={() => {
          endDrag();
          setHoverIdx(null);
        }}
      >
        <defs>
          {activeSeries.map((s, idx) => (
            <linearGradient
              key={s.name}
              id={`${gradPrefix}_${idx}_${s.name.replace(/[^a-zA-Z0-9]/g, "")}`}
              x1="0"
              y1="0"
              x2="0"
              y2="1"
            >
              <stop offset="0%" stopColor={s.color} stopOpacity="0.16" />
              <stop offset="100%" stopColor={s.color} stopOpacity="0.01" />
            </linearGradient>
          ))}
        </defs>

        <rect
          x={padL}
          y={padT}
          width={plotW}
          height={plotH}
          rx="3"
          fill="#fafafa"
          stroke="#e4e4e7"
          strokeWidth="0.8"
        />

        {/* Vertical oscilloscope gridlines */}
        {(large ? [0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875] : [0.25, 0.5, 0.75]).map((t) => {
          const x = padL + plotW * t;
          return (
            <line
              key={`vg_${t}`}
              x1={x}
              x2={x}
              y1={padT}
              y2={padT + plotH}
              stroke="#ececf0"
              strokeWidth="0.75"
              strokeDasharray="2 2"
            />
          );
        })}

        {/* Horizontal gridlines + Y ticks */}
        {[0, 0.25, 0.5, 0.75, 1].map((t) => {
          const y = padT + plotH * (1 - t);
          const v = yMin + ySpan * t;
          const showLabel = large || t === 0 || t === 0.5 || t === 1;
          return (
            <g key={`hg_${t}`}>
              <line
                x1={padL}
                x2={W - padR}
                y1={y}
                y2={y}
                stroke={t === 0.5 ? "#e4e4e7" : "#f1f1f4"}
                strokeWidth="0.75"
                strokeDasharray={t === 0 || t === 1 ? undefined : "2 2"}
              />
              {showLabel && (
                <text
                  x={padL - 5}
                  y={y + 3}
                  textAnchor="end"
                  fontSize={large ? "10" : "8"}
                  fill="#a1a1aa"
                  fontFamily="ui-monospace, monospace"
                >
                  {fmtNum(v)}
                </text>
              )}
            </g>
          );
        })}

        {/* Threshold limit lines */}
        {typeof spec.limit_max === "number" && Number.isFinite(spec.limit_max) && (
          <g>
            <line
              x1={padL}
              x2={W - padR}
              y1={toY(spec.limit_max)}
              y2={toY(spec.limit_max)}
              stroke="#f43f5e"
              strokeWidth="1"
              strokeDasharray="3 2"
            />
            <text
              x={W - padR - 3}
              y={toY(spec.limit_max) - 3}
              textAnchor="end"
              fontSize={large ? "9.5" : "7.5"}
              fill="#e11d48"
              fontFamily="ui-monospace, monospace"
            >
              max {fmtNum(spec.limit_max)}
            </text>
          </g>
        )}
        {typeof spec.limit_min === "number" && Number.isFinite(spec.limit_min) && (
          <line
            x1={padL}
            x2={W - padR}
            y1={toY(spec.limit_min)}
            y2={toY(spec.limit_min)}
            stroke="#f43f5e"
            strokeWidth="1"
            strokeDasharray="3 2"
          />
        )}

        {/* Waveform Traces + Area Fill */}
        {activeSeries.map((s, idx) => {
          const coords: Array<[number, number, number]> = [];
          for (let gi = vStart; gi <= Math.min(vEnd, s.values.length - 1); gi++) {
            coords.push([toX(gi), toY(s.values[gi]), gi]);
          }
          if (coords.length === 0) return null;
          const pts = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
          const areaPts = `${coords[0][0].toFixed(1)},${(padT + plotH).toFixed(1)} ${pts} ${coords[
            coords.length - 1
          ][0].toFixed(1)},${(padT + plotH).toFixed(1)}`;
          const gradId = `${gradPrefix}_${idx}_${s.name.replace(/[^a-zA-Z0-9]/g, "")}`;
          return (
            <g key={s.name}>
              <polygon points={areaPts} fill={`url(#${gradId})`} />
              <polyline
                fill="none"
                stroke={s.color}
                strokeWidth={large ? "1.9" : "1.6"}
                strokeLinejoin="round"
                strokeLinecap="round"
                points={pts}
              />
              {coords.length <= (large ? 40 : 18) &&
                coords.map(([cx, cy, gi]) => (
                  <circle
                    key={gi}
                    cx={cx}
                    cy={cy}
                    r={hoverIdx === gi ? 3.5 : large ? 2.4 : 1.8}
                    fill="#ffffff"
                    stroke={s.color}
                    strokeWidth="1.4"
                  />
                ))}
            </g>
          );
        })}

        {/* Hover Crosshair */}
        {hoverIdx !== null && hoverIdx >= vStart && hoverIdx <= vEnd && (
          <g>
            <line
              x1={toX(hoverIdx)}
              x2={toX(hoverIdx)}
              y1={padT}
              y2={padT + plotH}
              stroke="#71717a"
              strokeWidth="0.9"
              strokeDasharray="2 2"
            />
            {activeSeries.map((s) => {
              const idx = Math.min(hoverIdx, s.values.length - 1);
              return (
                <circle
                  key={`hc_${s.name}`}
                  cx={toX(idx)}
                  cy={toY(s.values[idx])}
                  r={large ? "4" : "3.1"}
                  fill={s.color}
                  stroke="#ffffff"
                  strokeWidth="1.3"
                />
              );
            })}
          </g>
        )}

        {/* X-axis ticks */}
        {(() => {
          const tickCount = large ? 5 : 3;
          const indices = Array.from(
            new Set(
              Array.from({ length: tickCount }, (_, k) =>
                Math.round(vStart + (k / (tickCount - 1)) * visSpan)
              )
            )
          );
          return indices.map((gi) => {
            const x = toX(gi);
            const txt = labels[gi] ?? String(gi);
            return (
              <text
                key={gi}
                x={x}
                y={H - (large ? 8 : 5)}
                textAnchor={gi === vStart ? "start" : gi === vEnd ? "end" : "middle"}
                fontSize={large ? "10" : "8"}
                fill="#a1a1aa"
                fontFamily="ui-monospace, monospace"
              >
                {txt.length > 10 ? `${txt.slice(0, 9)}…` : txt}
              </text>
            );
          });
        })()}
      </svg>

      {/* Bottom Telemetry Strip */}
      <div className="flex items-center justify-between gap-1.5 text-[9.5px] font-mono text-zinc-500 bg-zinc-50/80 border border-zinc-100 rounded px-2 py-1 flex-wrap">
        {spec.summary ? (
          <span className="truncate">{spec.summary}</span>
        ) : (
          <>
            <span className="text-zinc-600 font-medium">{primary.name}</span>
            <div className="flex items-center gap-2 shrink-0">
              <span>min {fmtNum(pMin)}</span>
              <span>max {fmtNum(pMax)}</span>
              <span>avg {fmtNum(pAvg)}</span>
              <span>Vpp {fmtNum(pVpp)}</span>
            </div>
          </>
        )}
      </div>
    </div>
  );
};

const WaveformSvgChart: React.FC<{ spec: ChartSpec }> = ({ spec }) => {
  const [modalOpen, setModalOpen] = useState(false);

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [modalOpen]);

  return (
    <>
      <WaveformCore spec={spec} onExpand={() => setModalOpen(true)} />
      {modalOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            onClick={() => setModalOpen(false)}
            className="fixed inset-0 z-[100] bg-zinc-900/35 backdrop-blur-[2px] flex items-center justify-center p-6"
          >
            <div
              onClick={(e) => e.stopPropagation()}
              className="w-[860px] max-w-[94vw] bg-white border border-zinc-200 rounded-2xl shadow-2xl p-5"
            >
              <WaveformCore spec={spec} large onClose={() => setModalOpen(false)} />
            </div>
          </div>,
          document.body
        )}
    </>
  );
};

const ValuePill: React.FC<{ val: any }> = ({ val }) => {
  if (val === null || val === undefined) {
    return <span className="text-[11px] font-mono italic text-zinc-400">null</span>;
  }
  if (typeof val === "boolean") {
    return (
      <span
        className={`inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold ${
          val ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"
        }`}
      >
        {String(val)}
      </span>
    );
  }
  if (typeof val === "number") {
    return <span className="text-[11px] font-mono font-medium text-indigo-600">{val}</span>;
  }
  return (
    <span className="block text-left text-[11px] font-mono text-zinc-800 whitespace-pre-wrap break-words leading-relaxed">
      {String(val)}
    </span>
  );
};

const TreeNode: React.FC<{
  k: string;
  val: any;
  path: string;
  saveAs?: string;
  depth?: number;
  onCopyExpr: (expr: string) => void;
  onCopyValue?: (value: string) => void;
}> = ({ k, val, path, saveAs, depth = 0, onCopyExpr, onCopyValue }) => {
  const isObj = val !== null && typeof val === "object";
  const isArr = Array.isArray(val);
  const [open, setOpen] = useState(depth < 1);
  const refExpr = saveAs ? `{{${saveAs}.${path}}}` : `{{${path}}}`;
  const isString = typeof val === "string";

  if (!isObj) {
    const valueText =
      val === null || val === undefined
        ? ""
        : typeof val === "string"
        ? val
        : String(val);
    const isStacked =
      isString && (val.length > 18 || val.includes("\n") || val.includes(" "));
    if (isStacked) {
      return (
        <div className="group px-2.5 py-1.5 hover:bg-zinc-50/80 rounded-md space-y-1">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-zinc-500 leading-4 truncate" title={k}>
              {k}
            </span>
            <div className="flex items-center gap-0.5 shrink-0 opacity-0 group-hover:opacity-100 transition-opacity">
              <button
                type="button"
                title="复制字段值"
                onClick={() => onCopyValue?.(valueText)}
                className="p-0.5 rounded text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 shrink-0"
              >
                <Copy className="w-3 h-3" />
              </button>
              <button
                type="button"
                title={`复制变量引用 ${refExpr}`}
                onClick={() => onCopyExpr(refExpr)}
                className="px-1 py-0.5 rounded text-[9px] font-mono font-semibold text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 shrink-0"
              >
                {"{{}}"}
              </button>
            </div>
          </div>
          <div className="min-w-0 px-2 py-1 rounded bg-zinc-50/90 border border-zinc-100/90 text-left">
            <ValuePill val={val} />
          </div>
        </div>
      );
    }
    return (
      <div className="group relative flex items-center justify-between gap-3 px-2.5 py-1.5 hover:bg-zinc-50 rounded-md">
        <span className="text-[11px] font-mono text-zinc-500 shrink-0 leading-5">{k}</span>
        <div className="min-w-0 leading-5 text-right truncate" title={valueText}>
          <ValuePill val={val} />
        </div>
        <div className="absolute right-1.5 top-1/2 -translate-y-1/2 flex items-center gap-0.5 bg-white/95 border border-zinc-200/80 shadow-xs rounded px-0.5 opacity-0 group-hover:opacity-100 pointer-events-none group-hover:pointer-events-auto transition-opacity">
          <button
            type="button"
            title="复制字段值"
            onClick={() => onCopyValue?.(valueText)}
            className="p-0.5 rounded text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 shrink-0"
          >
            <Copy className="w-3 h-3" />
          </button>
          <button
            type="button"
            title={`复制变量引用 ${refExpr}`}
            onClick={() => onCopyExpr(refExpr)}
            className="px-1 py-0.5 rounded text-[9px] font-mono font-semibold text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 shrink-0"
          >
            {"{{}}"}
          </button>
        </div>
      </div>
    );
  }

  const entries = isArr
    ? val.map((v: any, i: number) => [String(i), v] as [string, any])
    : Object.entries(val);
  return (
    <div className="rounded-md">
      <div
        onClick={() => setOpen((v) => !v)}
        className="group flex items-center justify-between gap-2 px-2 py-1.5 hover:bg-zinc-50 rounded-md cursor-pointer select-none"
      >
        <div className="flex items-center gap-1 min-w-0">
          {open ? (
            <ChevronDown className="w-3 h-3 text-zinc-400 shrink-0" />
          ) : (
            <ChevronRight className="w-3 h-3 text-zinc-400 shrink-0" />
          )}
          <span className="text-[11px] font-mono font-medium text-zinc-700 truncate">{k}</span>
          <span className="text-[10px] font-mono text-zinc-400">
            {isArr ? `[${entries.length}]` : `{${entries.length}}`}
          </span>
        </div>
        <button
          type="button"
          title={`复制引用 ${refExpr}`}
          onClick={(e) => {
            e.stopPropagation();
            onCopyExpr(refExpr);
          }}
          className="opacity-0 group-hover:opacity-100 p-0.5 rounded text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 transition-opacity shrink-0"
        >
          <Copy className="w-3 h-3" />
        </button>
      </div>
      {open && (
        <div className="ml-3 pl-2 border-l border-zinc-200/80 space-y-0.5">
          {entries.length === 0 ? (
            <div className="px-2 py-1 text-[10px] font-mono text-zinc-400">空</div>
          ) : (
            entries.map(([ck, cv]) => (
              <TreeNode
                key={ck}
                k={ck}
                val={cv}
                path={isArr ? `${path}[${ck}]` : `${path}.${ck}`}
                saveAs={saveAs}
                depth={depth + 1}
                onCopyExpr={onCopyExpr}
                onCopyValue={onCopyValue}
              />
            ))
          )}
        </div>
      )}
    </div>
  );
};

function extractBalancedJson(text: string): { parsed: any; restLines: string[] } | null {
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch !== "{" && ch !== "[") continue;
    const open = ch;
    const close = ch === "{" ? "}" : "]";
    let depth = 0;
    let inStr = false;
    let esc = false;
    for (let j = i; j < text.length; j++) {
      const c = text[j];
      if (inStr) {
        if (esc) {
          esc = false;
        } else if (c === "\\") {
          esc = true;
        } else if (c === '"') {
          inStr = false;
        }
        continue;
      }
      if (c === '"') {
        inStr = true;
      } else if (c === open) {
        depth++;
      } else if (c === close) {
        depth--;
        if (depth === 0) {
          const candidate = text.slice(i, j + 1);
          try {
            const parsed = JSON.parse(candidate);
            if (parsed !== null && typeof parsed === "object") {
              const before = text.slice(0, i);
              const after = text.slice(j + 1);
              const restLines = [...before.split(/\r?\n/), ...after.split(/\r?\n/)]
                .map((s) => s.trim())
                .filter(Boolean);
              return { parsed, restLines };
            }
          } catch {
            // keep scanning
          }
          break;
        }
      }
    }
  }
  return null;
}

function parsePythonLiteral(text: string): any | null {
  // 安全解析 Python repr 风格的 dict/list/primitive（不执行代码），兼容旧输出缓存与脚本 stdout
  let i = 0;
  const n = text.length;
  const skipWs = () => {
    while (i < n && /\s/.test(text[i])) i++;
  };
  const parseString = (quote: string): string | null => {
    if (text[i] !== quote) return null;
    i++;
    let out = "";
    while (i < n) {
      const c = text[i++];
      if (c === "\\") {
        if (i >= n) return null;
        const esc = text[i++];
        const map: Record<string, string> = {
          n: "\n",
          r: "\r",
          t: "\t",
          b: "\b",
          f: "\f",
          v: "\v",
          "0": "\0",
          "\\": "\\",
          "'": "'",
          '"': '"',
        };
        if (esc === "x" && i + 2 <= n) {
          const hex = text.slice(i, i + 2);
          if (/^[0-9a-fA-F]{2}$/.test(hex)) {
            out += String.fromCharCode(parseInt(hex, 16));
            i += 2;
            continue;
          }
        }
        if (esc === "u" && i + 4 <= n) {
          const hex = text.slice(i, i + 4);
          if (/^[0-9a-fA-F]{4}$/.test(hex)) {
            out += String.fromCharCode(parseInt(hex, 16));
            i += 4;
            continue;
          }
        }
        out += esc in map ? map[esc] : esc;
      } else if (c === quote) {
        return out;
      } else {
        out += c;
      }
    }
    return null;
  };
  const parseValue = (): any => {
    skipWs();
    if (i >= n) return undefined;
    const c = text[i];
    if (c === "'" || c === '"') return parseString(c);
    if (text.startsWith("True", i)) {
      i += 4;
      return true;
    }
    if (text.startsWith("False", i)) {
      i += 5;
      return false;
    }
    if (text.startsWith("None", i)) {
      i += 4;
      return null;
    }
    if (c === "{") {
      i++;
      const obj: Record<string, any> = {};
      skipWs();
      if (text[i] === "}") {
        i++;
        return obj;
      }
      while (i < n) {
        skipWs();
        let key: any;
        if (text[i] === "'" || text[i] === '"') key = parseString(text[i]);
        else {
          const start = i;
          while (i < n && /[^\s:]/.test(text[i])) i++;
          key = text.slice(start, i);
        }
        if (key === null || key === undefined) return undefined;
        skipWs();
        if (text[i] !== ":") return undefined;
        i++;
        const val = parseValue();
        if (val === undefined) return undefined;
        obj[String(key)] = val;
        skipWs();
        if (text[i] === ",") {
          i++;
          skipWs();
          if (text[i] === "}") {
            i++;
            return obj;
          }
          continue;
        }
        if (text[i] === "}") {
          i++;
          return obj;
        }
        return undefined;
      }
      return undefined;
    }
    if (c === "[" || c === "(") {
      const close = c === "[" ? "]" : ")";
      i++;
      const arr: any[] = [];
      skipWs();
      if (text[i] === close) {
        i++;
        return arr;
      }
      while (i < n) {
        const val = parseValue();
        if (val === undefined) return undefined;
        arr.push(val);
        skipWs();
        if (text[i] === ",") {
          i++;
          skipWs();
          if (text[i] === close) {
            i++;
            return arr;
          }
          continue;
        }
        if (text[i] === close) {
          i++;
          return arr;
        }
        return undefined;
      }
      return undefined;
    }
    const numMatch = text.slice(i).match(/^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/);
    if (numMatch) {
      i += numMatch[0].length;
      const num = Number(numMatch[0]);
      return Number.isFinite(num) ? num : undefined;
    }
    return undefined;
  };
  try {
    const val = parseValue();
    skipWs();
    if (val === undefined || i !== n) return null;
    return val;
  } catch {
    return null;
  }
}

function parseMixedOutput(raw: any): { value: any; extraLines: string[] } {
  if (typeof raw !== "string") return { value: raw, extraLines: [] };
  const trimmed = raw.trim();
  if (!trimmed) return { value: raw, extraLines: [] };

  // 1. Pure JSON object / array
  if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
    try {
      return { value: JSON.parse(trimmed), extraLines: [] };
    } catch {
      // try Python repr fallback (e.g. {'path': 'a.txt'})
      const py = parsePythonLiteral(trimmed);
      if (py !== null && typeof py === "object") {
        return { value: py, extraLines: [] };
      }
    }
  }

  // 2. HTTP status prefix: "200 {...}"
  const m = trimmed.match(/^(\d{3})\s+([\{\[][\s\S]*[\}\]])$/);
  if (m) {
    try {
      return { value: JSON.parse(m[2]), extraLines: [] };
    } catch {
      // fall through
    }
  }

  // 3. Mixed stdout: JSON line(s) + extra log / artifact path lines
  const lines = trimmed.split(/\r?\n/);
  if (lines.length > 1) {
    for (let idx = 0; idx < lines.length; idx++) {
      const ln = lines[idx].trim();
      if ((ln.startsWith("{") && ln.endsWith("}")) || (ln.startsWith("[") && ln.endsWith("]"))) {
        try {
          const parsed = JSON.parse(ln);
          if (parsed !== null && typeof parsed === "object") {
            const extraLines = lines
              .filter((_, i) => i !== idx)
              .map((s) => s.trim())
              .filter(Boolean);
            return { value: parsed, extraLines };
          }
        } catch {
          // continue
        }
      }
    }
  }

  // 4. Multi-line balanced JSON block embedded in plain text
  const embedded = extractBalancedJson(trimmed);
  if (embedded) {
    return { value: embedded.parsed, extraLines: embedded.restLines };
  }

  return { value: raw, extraLines: [] };
}

function splitTaggedLine(line: string): { tag?: string; body: string } {
  const m = line.match(/^([A-Za-z][A-Za-z0-9_-]{0,12})\s+(.+)$/);
  if (m && (/[\\/]/.test(m[2]) || /\.[a-z0-9]{1,5}$/i.test(m[2]))) {
    return { tag: m[1].toUpperCase(), body: m[2].trim() };
  }
  return { body: line };
}


const IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif|bmp)(\?.*)?$/i;

function isImageLike(name?: string, contentType?: string): boolean {
  if (typeof contentType === "string" && contentType.toLowerCase().startsWith("image/")) {
    return true;
  }
  if (typeof name === "string" && IMAGE_EXT_RE.test(name.trim())) {
    return true;
  }
  return false;
}

function fmtBytes(n?: number): string {
  if (typeof n !== "number" || !Number.isFinite(n) || n <= 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export function extractOutputImages(
  attachments?: any[],
  meta?: Record<string, any>,
  savedFileUrls?: Record<string, string>,
  value?: any
): ResolvedImage[] {
  const out: ResolvedImage[] = [];
  const seenSrc = new Set<string>();
  const pushImg = (img: ResolvedImage) => {
    if (!img.src || seenSrc.has(img.src)) return;
    seenSrc.add(img.src);
    out.push(img);
  };

  const metaW = typeof meta?.width === "number" ? meta.width : undefined;
  const metaH = typeof meta?.height === "number" ? meta.height : undefined;

  if (Array.isArray(attachments)) {
    for (const att of attachments) {
      if (!att || typeof att !== "object") continue;
      const name = String(att.name || att.saved_file || "image.png");
      const ct = String(att.content_type || "");
      const savedUrl = att.saved_file && savedFileUrls ? savedFileUrls[att.saved_file] : "";
      const src =
        (typeof att.data_url === "string" && att.data_url) ||
        (typeof att.url === "string" && att.url) ||
        savedUrl ||
        "";
      if (src && (src.startsWith("data:image/") || isImageLike(name, ct) || isImageLike(src))) {
        pushImg({
          src,
          name,
          width: typeof att.width === "number" ? att.width : metaW,
          height: typeof att.height === "number" ? att.height : metaH,
          size: typeof att.size === "number" ? att.size : undefined,
          contentType: ct || undefined,
        });
      }
    }
  }

  if (savedFileUrls && typeof savedFileUrls === "object") {
    for (const [rel, url] of Object.entries(savedFileUrls)) {
      if (typeof url === "string" && url && isImageLike(rel)) {
        const base = rel.includes("/") ? rel.slice(rel.lastIndexOf("/") + 1) : rel;
        pushImg({ src: url, name: base, width: metaW, height: metaH });
      }
    }
  }

  const metaImages = Array.isArray(meta?.images)
    ? meta!.images
    : meta?.image && typeof meta.image === "object"
    ? [meta.image]
    : [];
  for (let i = 0; i < metaImages.length; i++) {
    const item = metaImages[i];
    if (!item) continue;
    if (typeof item === "string" && item.startsWith("data:image/")) {
      pushImg({ src: item, name: `image_${i + 1}.png`, width: metaW, height: metaH });
    } else if (typeof item === "object") {
      const src =
        item.data_url ||
        item.url ||
        item.src ||
        (typeof item.base64 === "string"
          ? item.base64.startsWith("data:")
            ? item.base64
            : `data:${item.content_type || "image/png"};base64,${item.base64}`
          : "");
      if (typeof src === "string" && src) {
        pushImg({
          src,
          name: String(item.name || item.title || `image_${i + 1}.png`),
          width: typeof item.width === "number" ? item.width : metaW,
          height: typeof item.height === "number" ? item.height : metaH,
          size: typeof item.size === "number" ? item.size : undefined,
        });
      }
    }
  }

  if (typeof value === "string" && value.startsWith("data:image/")) {
    pushImg({ src: value, name: "output.png", width: metaW, height: metaH });
  } else if (value && typeof value === "object" && !Array.isArray(value)) {
    const dataUrl = value.data_url || value.image_data_url;
    if (typeof dataUrl === "string" && dataUrl.startsWith("data:image/")) {
      pushImg({ src: dataUrl, name: String(value.name || "output.png"), width: metaW, height: metaH });
    }
  }

  return out;
}

export const ImagePreviewCard: React.FC<{ image: ResolvedImage }> = ({ image }) => {
  const [modalOpen, setModalOpen] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number } | null>(null);

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [modalOpen]);

  const w = image.width || naturalSize?.w;
  const h = image.height || naturalSize?.h;
  const sizeLabel = fmtBytes(image.size);

  return (
    <>
      <div className="bg-white border border-zinc-200/80 rounded-lg overflow-hidden">
        <div className="px-2.5 py-1.5 bg-zinc-50/90 border-b border-zinc-200/70 flex items-center justify-between gap-2 text-[10px]">
          <div className="flex items-center gap-1.5 min-w-0">
            <ImageIcon className="w-3 h-3 text-indigo-500 shrink-0" />
            <span className="font-mono text-zinc-700 truncate" title={image.name}>
              {image.name}
            </span>
            {w && h ? (
              <span className="px-1.5 py-0.5 rounded bg-zinc-200/70 text-zinc-600 font-mono text-[9.5px] shrink-0">
                {w}×{h}
              </span>
            ) : null}
            {sizeLabel ? (
              <span className="text-zinc-400 font-mono text-[9.5px] shrink-0">{sizeLabel}</span>
            ) : null}
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <a
              href={image.src}
              download={image.name}
              title="下载原图"
              className="p-1 rounded hover:bg-zinc-200/70 text-zinc-500 hover:text-zinc-800"
            >
              <Download className="w-3 h-3" />
            </a>
            <button
              type="button"
              onClick={() => setModalOpen(true)}
              title="放大查看原图"
              className="p-1 rounded hover:bg-zinc-200/70 text-zinc-500 hover:text-zinc-800"
            >
              <Maximize2 className="w-3 h-3" />
            </button>
          </div>
        </div>
        <div
          onClick={() => setModalOpen(true)}
          className="bg-zinc-100/80 p-2 flex items-center justify-center cursor-zoom-in"
        >
          <img
            src={image.src}
            alt={image.name}
            onLoad={(e) => {
              const el = e.currentTarget;
              if (el.naturalWidth && el.naturalHeight) {
                setNaturalSize({ w: el.naturalWidth, h: el.naturalHeight });
              }
            }}
            className="max-h-[260px] max-w-full object-contain rounded shadow-xs"
          />
        </div>
      </div>

      {modalOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            onClick={() => setModalOpen(false)}
            className="fixed inset-0 z-[100] bg-zinc-900/75 backdrop-blur-[2px] flex items-center justify-center p-6"
          >
            <div
              onClick={(e) => e.stopPropagation()}
              className="max-w-[94vw] max-h-[92vh] bg-white border border-zinc-200 rounded-2xl shadow-2xl flex flex-col overflow-hidden"
            >
              <div className="px-4 py-2.5 bg-zinc-50 border-b border-zinc-200 flex items-center justify-between gap-4">
                <div className="flex items-center gap-2 min-w-0 text-xs">
                  <ImageIcon className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
                  <span className="font-mono font-semibold text-zinc-800 truncate">{image.name}</span>
                  {w && h ? (
                    <span className="px-1.5 py-0.5 rounded bg-zinc-200/70 text-zinc-600 font-mono text-[10px]">
                      {w}×{h}
                    </span>
                  ) : null}
                  {sizeLabel ? (
                    <span className="text-zinc-400 font-mono text-[10px]">{sizeLabel}</span>
                  ) : null}
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <a
                    href={image.src}
                    download={image.name}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-zinc-200 bg-white text-[11px] text-zinc-700 hover:bg-zinc-50"
                  >
                    <Download className="w-3 h-3" />
                    下载
                  </a>
                  <button
                    type="button"
                    onClick={() => setModalOpen(false)}
                    title="关闭 (Esc)"
                    className="p-1.5 rounded-md text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/70"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>
              <div className="flex-1 overflow-auto bg-zinc-900/5 p-4 flex items-center justify-center">
                <img
                  src={image.src}
                  alt={image.name}
                  className="max-w-[88vw] max-h-[80vh] object-contain rounded shadow"
                />
              </div>
            </div>
          </div>,
          document.body
        )}
    </>
  );
};

export const StructuredOutputView: React.FC<StructuredOutputViewProps> = ({
  value: rawValue,
  saveAs,
  metrics,
  charts: explicitCharts,
  views: explicitViews,
  attachments,
  meta,
  savedFileUrls,
  error,
  branch,
  onCopied,
  tokenPinned,
  onTogglePinToken,
  isRunning,
  nodeLabel,
  templatePrompt,
  onSendFollowUp,
  onResetSession,
  compact = false,
}) => {
  const { value, extraLines } = useMemo(() => parseMixedOutput(rawValue), [rawValue]);
  const { charts, isExplicit } = useMemo(
    () => normalizeCharts(explicitCharts, value),
    [explicitCharts, value]
  );
  const images = useMemo(
    () => extractOutputImages(attachments, meta, savedFileUrls, value),
    [attachments, meta, savedFileUrls, value]
  );
  const agentOutput = useMemo(() => (isAgentOutput(value) ? value : null), [value]);
  const contextOutput = useMemo(() => (!agentOutput && isContextOutput(value) ? value : null), [agentOutput, value]);
  const workspaceFileOutput = useMemo(
    () => (!agentOutput && !contextOutput && isWorkspaceFileOutput(value) ? value : null),
    [agentOutput, contextOutput, value]
  );
  const agentActionsCount = agentOutput && Array.isArray(agentOutput.actions) ? agentOutput.actions.length : 0;
  const hasExplicitViews = Array.isArray(explicitViews) && explicitViews.length > 0;
  const isCompactAgentMode = Boolean(compact && agentOutput);
  const defaultMode: "views" | "agent" | "actions" | "context" | "file" | "image" | "tree" | "chart" =
    hasExplicitViews && !isCompactAgentMode
      ? "views"
      :
    agentOutput
      ? "agent"
      : contextOutput
        ? "context"
        : workspaceFileOutput
          ? "file"
          : images.length > 0
            ? "image"
            : isExplicit
              ? "chart"
              : "tree";
  const [mode, setMode] = useState<"views" | "agent" | "actions" | "context" | "file" | "image" | "tree" | "chart">(defaultMode);
  useEffect(() => {
    setMode(defaultMode);
  }, [defaultMode, rawValue, attachments]);
  const [copiedFlag, setCopiedFlag] = useState(false);

  const copyText = (text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedFlag(true);
    setTimeout(() => setCopiedFlag(false), 1200);
    onCopied?.(text);
  };

  const isComplex = value !== null && typeof value === "object";
  const metricEntries = Object.entries(metrics || {}).filter(([mk]) =>
    agentOutput ? mk !== "duration_ms" && mk !== "total_tokens" : true
  );
  const isCompactViewMode = Boolean(compact && (agentOutput || hasExplicitViews));

  return (
    <div className="space-y-2">
      {/* Toolbar: clean domain tabs (no redundant 结构化 / JSON tabs) + copy */}
      {!isCompactViewMode && (hasExplicitViews || agentOutput || images.length > 0 || charts.length > 0 || branch) && (
        <div className="flex items-center justify-between gap-2 flex-nowrap">
          <div className="inline-flex items-center rounded-md bg-zinc-200/70 p-0.5 text-[10.5px] shrink-0">
            {hasExplicitViews && (
              <button
                type="button"
                onClick={() => setMode("views")}
                className={`px-2 py-0.5 rounded font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 transition-colors ${
                  mode === "views"
                    ? "bg-white text-indigo-700 shadow-sm"
                    : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                视图 ({explicitViews!.length})
              </button>
            )}
            {agentOutput && (
              <>
                <button
                  type="button"
                  onClick={() => setMode("agent")}
                  className={`px-2 py-0.5 rounded font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 transition-colors ${
                    mode === "agent"
                      ? "bg-white text-violet-700 shadow-sm"
                      : "text-zinc-500 hover:text-zinc-800"
                  }`}
                >
                  <MessageSquareText className="w-3 h-3 shrink-0" />
                  回复
                </button>
                <button
                  type="button"
                  onClick={() => setMode("actions")}
                  className={`px-2 py-0.5 rounded font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 transition-colors ${
                    mode === "actions"
                      ? "bg-white text-violet-700 shadow-sm"
                      : "text-zinc-500 hover:text-zinc-800"
                  }`}
                >
                  <Wrench className="w-3 h-3 shrink-0" />
                  动作记录{agentActionsCount > 0 ? ` (${agentActionsCount})` : ""}
                </button>
              </>
            )}
            {images.length > 0 && (
              <button
                type="button"
                onClick={() => setMode("image")}
                className={`px-2 py-0.5 rounded font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 transition-colors ${
                  mode === "image"
                    ? "bg-white text-indigo-700 shadow-sm"
                    : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                <ImageIcon className="w-3 h-3 shrink-0" />
                图像{images.length > 1 ? ` (${images.length})` : ""}
              </button>
            )}
            {charts.length > 0 && (
              <button
                type="button"
                onClick={() => setMode("chart")}
                className={`px-2 py-0.5 rounded font-medium inline-flex items-center gap-1 whitespace-nowrap shrink-0 transition-colors ${
                  mode === "chart"
                    ? "bg-white text-indigo-700 shadow-sm"
                    : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                <Activity className="w-3 h-3 shrink-0" />
                波形
              </button>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {branch && (
              <span className="text-[10px] font-mono text-indigo-600 bg-indigo-50 px-1.5 py-0.5 rounded whitespace-nowrap">
                {branch}
              </span>
            )}
            {!agentOutput && (
              <button
                type="button"
                onClick={() => copyText(typeof value === "string" ? value : JSON.stringify(value, null, 2))}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10.5px] text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60 whitespace-nowrap"
              >
                {copiedFlag ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
                {copiedFlag ? "已复制" : "复制"}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Error Banner */}
      {error && (
        <div className="p-2 rounded-lg bg-rose-50 border border-rose-200 text-[11px] text-rose-700 font-mono whitespace-pre-wrap break-all">
          {error}
        </div>
      )}

      {/* Metrics Chips */}
      {!isCompactViewMode && metricEntries.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {metricEntries.map(([mk, mv]) => (
            <span
              key={mk}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white border border-zinc-200 text-[10px] font-mono"
            >
              <span className="text-zinc-400">{mk}:</span>
              <span className="text-indigo-600 font-semibold">{String(mv)}</span>
            </span>
          ))}
        </div>
      )}

      {/* Dynamic Working Banner for non-agent running steps */}
      {isRunning && !agentOutput && <LiveWorkingBanner label="节点正在执行中..." />}

      {/* Output Body */}
      {mode === "views" && hasExplicitViews && !isCompactAgentMode ? (
        <OutputViewsRenderer views={explicitViews!} ctx={{ onCopied, compact }} />
      ) : mode === "agent" && agentOutput ? (
        <AgentReplyView
          data={agentOutput}
          onCopy={copyText}
          onOpenActions={() => setMode("actions")}
          tokenPinned={tokenPinned}
          onTogglePinToken={onTogglePinToken}
          isRunning={isRunning}
          nodeLabel={nodeLabel}
          templatePrompt={templatePrompt}
          onSendFollowUp={onSendFollowUp}
          onResetSession={onResetSession}
          compact={compact}
        />
      ) : mode === "actions" && agentOutput ? (
        <AgentActionsView data={agentOutput} onCopy={copyText} />
      ) : mode === "context" && contextOutput ? (
        <HarnessContextOutputView data={contextOutput} onCopy={copyText} />
      ) : mode === "file" && workspaceFileOutput ? (
        <WorkspaceFileOutputView data={workspaceFileOutput} onCopy={copyText} />
      ) : mode === "image" && images.length > 0 ? (
        <div className="space-y-2">
          {images.map((img, idx) => (
            <ImagePreviewCard key={`${img.name}_${idx}`} image={img} />
          ))}
          {typeof value === "string" && value.trim() && !value.startsWith("data:image/") && (
            <div className="px-2.5 py-1.5 rounded-md bg-white border border-zinc-200/80 text-[11px] font-mono text-zinc-600 break-all">
              {value}
            </div>
          )}
        </div>
      ) : mode === "chart" && charts.length > 0 ? (
        <div className="space-y-2">
          {charts.map((c, idx) => (
            <WaveformSvgChart key={idx} spec={c} />
          ))}
        </div>

      ) : isComplex ? (
        <div className="space-y-2">
          <div className="bg-white border border-zinc-200/80 rounded-lg p-1.5 divide-y divide-zinc-100/80">
            {Object.entries(value).length === 0 ? (
              <div className="px-2 py-3 text-center text-[11px] text-zinc-400">空对象 {"{}"}</div>
            ) : (
              Object.entries(value).map(([k, v]) => (
                <TreeNode
                  key={k}
                  k={k}
                  val={v}
                  path={k}
                  saveAs={saveAs}
                  onCopyExpr={copyText}
                  onCopyValue={copyText}
                />
              ))
            )}
          </div>
          {extraLines.length > 0 && (
            <div className="bg-white border border-zinc-200/80 rounded-lg p-2 space-y-1">
              <div className="text-[10px] font-medium text-zinc-400 px-1">附加输出 ({extraLines.length})</div>
              {extraLines.map((line, i) => {
                const { tag, body } = splitTaggedLine(line);
                return (
                  <div
                    key={i}
                    className="group flex items-start justify-between gap-2 px-1.5 py-1 rounded hover:bg-zinc-50 text-[11px] font-mono"
                  >
                    <div className="flex items-start gap-1.5 min-w-0">
                      {tag && (
                        <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200/70 text-[9.5px] font-semibold shrink-0">
                          {tag}
                        </span>
                      )}
                      <span className="text-zinc-700 break-all leading-relaxed">{body}</span>
                    </div>
                    <button
                      type="button"
                      title="复制内容"
                      onClick={() => copyText(body)}
                      className="opacity-0 group-hover:opacity-100 p-0.5 rounded text-zinc-400 hover:text-indigo-600 hover:bg-indigo-50 transition-opacity shrink-0"
                    >
                      <Copy className="w-3 h-3" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      ) : typeof value === "string" && value.includes("\n") ? (
        <pre className="text-[11px] font-mono text-zinc-700 bg-white border border-zinc-200/80 rounded-lg p-2.5 overflow-x-auto whitespace-pre-wrap break-all leading-relaxed">
          {value}
        </pre>
      ) : (
        <div className="bg-white border border-zinc-200/80 rounded-lg p-2.5 flex items-center justify-between gap-2">
          <ValuePill val={value} />
          {saveAs && (
            <button
              type="button"
              onClick={() => copyText(`{{${saveAs}}}`)}
              className="text-[10px] font-mono text-indigo-600 hover:underline shrink-0"
            >
              {`{{${saveAs}}}`}
            </button>
          )}
        </div>
      )}
    </div>
  );
};
