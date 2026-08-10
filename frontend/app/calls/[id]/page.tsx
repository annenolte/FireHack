"use client";

import { useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { subscribe, hangup, type CallEvent } from "@/lib/ws";

type Turn = { speaker: "akira" | "rep"; text: string; partial?: boolean; id?: string };
type ToolEntry = { t: number; label: string; detail: string; tone: "tool" | "barge" | "info" };

const PHASES = ["opening", "midgame", "endgame"] as const;

/** Index of the still-streaming akira turn, or -1. */
function lastPartialIndex(turns: Turn[]): number {
  for (let i = turns.length - 1; i >= 0; i--) {
    if (turns[i].speaker === "akira" && turns[i].partial) return i;
  }
  return -1;
}

export default function CallPage() {
  const { id } = useParams<{ id: string }>();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [feed, setFeed] = useState<ToolEntry[]>([]);
  const [status, setStatus] = useState("connecting");
  const [phase, setPhase] = useState<string>("opening");
  const [goal, setGoal] = useState("");
  const [killed, setKilled] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!id) return;
    return subscribe(id, (e) => handle(e));

    function handle(e: CallEvent) {
      switch (e.kind) {
        case "snapshot":
          setGoal(e.call?.goal ?? "");
          setStatus(e.call?.status ?? "");
          e.call?.events.forEach(handle);
          break;

        // The open partial is not always the last turn: the rep can start talking
        // while akira is still streaming, which puts a "them" bubble in between. Find
        // the partial by searching backwards, or the final text lands as a duplicate.
        case "agent_delta":
          setTurns((prev) => {
            const i = lastPartialIndex(prev);
            if (i === -1) return [...prev, { speaker: "akira", text: e.text ?? "", partial: true }];
            const next = [...prev];
            next[i] = { ...next[i], text: next[i].text + (e.text ?? "") };
            return next;
          });
          break;

        case "agent_said":
          setTurns((prev) => {
            const i = lastPartialIndex(prev);
            if (i === -1) return [...prev, { speaker: "akira", text: e.text ?? "" }];
            const next = [...prev];
            next[i] = { speaker: "akira", text: e.text ?? "" };
            return next;
          });
          break;

        // Slot reserved when they stopped talking, so their line stays in the order
        // it was actually spoken rather than the order Whisper finished.
        case "rep_pending":
          setTurns((prev) => [...prev, { speaker: "rep", text: "", id: e.item_id, partial: true }]);
          break;

        case "rep_said": {
          const text = e.text?.trim();
          setTurns((prev) => {
            const i = prev.findIndex((t) => t.speaker === "rep" && t.partial && t.id === e.item_id);
            if (i === -1) return text ? [...prev, { speaker: "rep", text }] : prev;
            if (!text) return prev.filter((_, j) => j !== i); // silence: drop the slot
            const next = [...prev];
            next[i] = { speaker: "rep", text, id: e.item_id };
            return next;
          });
          break;
        }

        case "tool_call":
          setFeed((f) => [
            ...f,
            { t: e.t, label: e.name ?? "tool", detail: e.arguments ?? "", tone: "tool" },
          ]);
          break;

        case "barge_in":
          setFeed((f) => [
            ...f,
            {
              t: e.t,
              label: "barge-in",
              detail: `interrupted at ${e.audio_end_ms}ms, buffer cleared`,
              tone: "barge",
            },
          ]);
          break;

        case "phase":
          setPhase(e.text ?? "opening");
          setFeed((f) => [
            ...f,
            { t: e.t, label: "phase", detail: e.text ?? "", tone: "info" },
          ]);
          break;

        case "status":
          if (e.status) setStatus(e.status);
          break;

        case "realtime_connected":
          setStatus("connected");
          break;
      }
    }
  }, [id]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  async function kill() {
    setKilled(true);
    await hangup(id);
  }

  const live = !["completed", "killed", "stream_closed", "failed"].includes(status);

  return (
    <main className="min-h-screen bg-neutral-950 text-neutral-100 p-6">
      <div className="max-w-6xl mx-auto space-y-5">
        <header className="flex items-start justify-between gap-6">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight">Akira</h1>
            <p className="text-neutral-400 text-sm mt-0.5 truncate">{goal || "—"}</p>
          </div>
          <button
            onClick={kill}
            disabled={!live || killed}
            className="shrink-0 rounded-lg bg-red-600 px-4 py-2 font-medium text-white
                       hover:bg-red-500 disabled:opacity-30 transition"
          >
            {killed ? "Ended" : "End call"}
          </button>
        </header>

        <div className="flex items-center gap-3 text-sm">
          <span className="flex items-center gap-2 text-neutral-400">
            <span
              className={`h-2 w-2 rounded-full ${
                live ? "bg-emerald-400 animate-pulse" : "bg-neutral-600"
              }`}
            />
            {status}
          </span>
          <span className="text-neutral-700">|</span>
          <div className="flex gap-1.5">
            {PHASES.map((p) => (
              <span
                key={p}
                className={`px-2.5 py-0.5 rounded-full text-xs border ${
                  p === phase
                    ? "bg-neutral-100 text-neutral-950 border-neutral-100"
                    : "border-neutral-800 text-neutral-600"
                }`}
              >
                {p}
              </span>
            ))}
          </div>
        </div>

        <div className="grid gap-5 lg:grid-cols-[1fr_20rem]">
          <section className="rounded-xl border border-neutral-800 bg-neutral-900/40 p-4
                              h-[65vh] overflow-y-auto space-y-3">
            {turns.length === 0 && (
              <p className="text-neutral-600 text-sm">Waiting for the call to connect…</p>
            )}
            {turns.map((turn, i) => (
              <div
                key={i}
                className={`flex ${turn.speaker === "akira" ? "justify-start" : "justify-end"}`}
              >
                <div
                  className={`max-w-[80%] rounded-xl px-3.5 py-2 text-sm leading-relaxed ${
                    turn.speaker === "akira"
                      ? "bg-neutral-800 text-neutral-100"
                      : "bg-blue-600/20 border border-blue-800/40 text-blue-100"
                  }`}
                >
                  <div className="text-[10px] uppercase tracking-wide opacity-50 mb-0.5">
                    {turn.speaker === "akira" ? "Akira" : "them"}
                  </div>
                  {turn.text}
                  {turn.partial && <span className="animate-pulse">▌</span>}
                </div>
              </div>
            ))}
            <div ref={bottom} />
          </section>

          <aside className="rounded-xl border border-neutral-800 bg-neutral-900/40 p-4
                            h-[65vh] overflow-y-auto">
            <h2 className="text-xs uppercase tracking-wide text-neutral-500 mb-3">
              Reasoning
            </h2>
            {feed.length === 0 && (
              <p className="text-neutral-600 text-sm">No tool calls yet.</p>
            )}
            <div className="space-y-2">
              {feed.map((entry, i) => (
                <div
                  key={i}
                  className={`rounded-lg border px-2.5 py-2 text-xs ${
                    entry.tone === "tool"
                      ? "border-amber-900/50 bg-amber-950/20"
                      : entry.tone === "barge"
                        ? "border-neutral-800 bg-neutral-900"
                        : "border-emerald-900/50 bg-emerald-950/20"
                  }`}
                >
                  <div className="flex justify-between gap-2">
                    <span className="font-medium">{entry.label}</span>
                    <span className="text-neutral-600 tabular-nums">
                      {entry.t.toFixed(1)}s
                    </span>
                  </div>
                  <div className="text-neutral-400 mt-0.5 break-words font-mono text-[11px]">
                    {entry.detail}
                  </div>
                </div>
              ))}
            </div>
          </aside>
        </div>
      </div>
    </main>
  );
}
