import { useCallback, useEffect, useState } from "react";
import { extractOutputImages, ImagePreviewCard } from "./StructuredOutputView";
import { CheckCircle2, Clock, RefreshCw, XCircle } from "lucide-react";
import { api, type RunSummaryItem } from "../api";

interface RunsViewProps {
  projectId: string;
  refreshTick: number;
}

export function RunsView({ projectId, refreshTick }: RunsViewProps) {
  const [runs, setRuns] = useState<RunSummaryItem[]>([]);
  const [filter, setFilter] = useState<"all" | "pass" | "fail">("all");
  const [activeId, setActiveId] = useState<string>("");
  const [detail, setDetail] = useState<any>(null);

  const loadRuns = useCallback(async () => {
    try {
      const list = await api.listRuns(projectId);
      setRuns(list);
      const target = list.some((r) => r.run_id === activeId) ? activeId : list[0]?.run_id || "";
      if (target) {
        setActiveId(target);
        setDetail(await api.getRun(projectId, target));
      } else {
        setActiveId("");
        setDetail(null);
      }
    } catch {}
  }, [projectId, activeId]);

  useEffect(() => {
    loadRuns();
  }, [projectId, refreshTick]);

  const selectRun = async (runId: string) => {
    setActiveId(runId);
    try {
      setDetail(await api.getRun(projectId, runId));
    } catch {}
  };

  const visible = runs.filter((r) => {
    if (filter === "all") return true;
    return filter === "pass" ? r.status_class === "pass" : r.status_class !== "pass";
  });

  return (
    <div className="flex h-full w-full min-w-0 flex-1 bg-white">
      <aside className="flex w-72 shrink-0 flex-col border-r border-zinc-200 bg-white">
        <div className="flex h-12 items-center justify-between border-b border-zinc-100 px-3.5">
          <div className="flex items-center gap-1 rounded-lg bg-zinc-100 p-0.5 text-[11px]">
            {(["all", "pass", "fail"] as const).map((k) => (
              <button
                key={k}
                onClick={() => setFilter(k)}
                className={`rounded-md px-2 py-1 font-medium transition-colors ${
                  filter === k ? "bg-white text-zinc-900 shadow-sm" : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                {k === "all" ? "全部" : k === "pass" ? "成功" : "失败"}
              </button>
            ))}
          </div>
          <button
            onClick={loadRuns}
            className="rounded-md p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="flex-1 space-y-1 overflow-y-auto p-2">
          {visible.length === 0 && (
            <div className="py-10 text-center text-xs text-zinc-400">暂无运行记录</div>
          )}
          {visible.map((r) => {
            const ok = r.status_class === "pass";
            return (
              <button
                key={r.run_id}
                onClick={() => selectRun(r.run_id)}
                className={`flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors ${
                  r.run_id === activeId ? "bg-indigo-50" : "hover:bg-zinc-50"
                }`}
              >
                {ok ? (
                  <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />
                ) : (
                  <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-500" />
                )}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-xs font-medium text-zinc-900">
                    {r.manifest?.plan_name || r.manifest?.plan_id || r.run_id}
                  </div>
                  <div className="mt-0.5 flex items-center justify-between font-mono text-[10px] text-zinc-400">
                    <span>{r.manifest?.started_at?.slice(5, 16) || r.run_id.slice(0, 12)}</span>
                    <span>{r.summary?.duration_ms ?? 0}ms</span>
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </aside>

      <div className="flex-1 min-w-0 overflow-y-auto bg-zinc-50 p-5">
        {detail ? (
          <div className="mx-auto max-w-4xl space-y-4">
            <div className="flex items-center justify-between rounded-xl border border-zinc-200 bg-white px-5 py-4">
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="text-sm font-semibold text-zinc-900">
                    {detail.manifest?.plan_name || detail.run_id}
                  </h2>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                      detail.status_class === "pass"
                        ? "bg-emerald-50 text-emerald-700"
                        : "bg-rose-50 text-rose-700"
                    }`}
                  >
                    {detail.summary?.exec_status || detail.summary?.status || detail.status_class}
                  </span>
                </div>
                <div className="mt-1 font-mono text-[11px] text-zinc-400">
                  {detail.run_id} · {detail.manifest?.started_at}
                </div>
              </div>
              <div className="flex items-center gap-5 text-right">
                <div>
                  <div className="text-[10px] text-zinc-400">步骤</div>
                  <div className="font-mono text-sm font-semibold text-zinc-900">
                    {detail.summary?.ok_count ?? 0}/{detail.summary?.total ?? 0}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-zinc-400">耗时</div>
                  <div className="flex items-center gap-1 font-mono text-sm font-semibold text-zinc-900">
                    <Clock className="h-3.5 w-3.5 text-zinc-400" />
                    {detail.summary?.duration_ms ?? 0}ms
                  </div>
                </div>
              </div>
            </div>

            <div className="overflow-hidden rounded-xl border border-zinc-200 bg-white">
              <div className="border-b border-zinc-100 px-4 py-2.5 text-xs font-semibold text-zinc-700">
                执行轨迹 ({(detail.steps || []).length})
              </div>
              <div className="divide-y divide-zinc-100">
                {(detail.steps || []).map((st: any, idx: number) => {
                  const ok = st.ok !== false;
                  const stepImages = extractOutputImages(st.attachments, st.meta, st.saved_file_urls, st.actual);
                  return (
                    <div key={idx} className="px-4 py-3">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          {ok ? (
                            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-500" />
                          ) : (
                            <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-500" />
                          )}
                          <span className="truncate text-xs font-medium text-zinc-900">
                            {st.label || st.action}
                          </span>
                          <span className="font-mono text-[11px] text-zinc-400">{st.action}</span>
                        </div>
                        <span className="shrink-0 font-mono text-[11px] text-zinc-400">
                          {st.duration_ms ?? 0}ms
                        </span>
                      </div>
                      {stepImages.length > 0 && (
                        <div className="mt-2 grid grid-cols-1 md:grid-cols-2 gap-2.5">
                          {stepImages.map((img, i) => (
                            <ImagePreviewCard key={`${img.name}_${i}`} image={img} />
                          ))}
                        </div>
                      )}
                      {st.actual !== undefined && st.actual !== "" && (
                        <pre className="mt-2 overflow-x-auto rounded-lg bg-zinc-50 px-3 py-2 font-mono text-[11px] text-zinc-700">
                          {typeof st.actual === "string" ? st.actual : JSON.stringify(st.actual, null, 2)}
                        </pre>
                      )}
                      {st.error && (
                        <div className="mt-2 rounded-lg bg-rose-50 px-3 py-1.5 font-mono text-[11px] text-rose-700">
                          {st.error}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-xs text-zinc-400">
            选择左侧记录查看明细
          </div>
        )}
      </div>
    </div>
  );
}
