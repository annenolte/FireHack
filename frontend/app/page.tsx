"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { startCall } from "@/lib/ws";

export default function Home() {
  const router = useRouter();
  const [to, setTo] = useState("");
  const [goal, setGoal] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function launch(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const call = await startCall(to, goal);
      router.push(`/calls/${call.call_id}`);
    } catch (err) {
      setError(String(err));
      setBusy(false);
    }
  }

  return (
    <main className="min-h-screen bg-neutral-950 text-neutral-100 flex items-center justify-center p-6">
      <form onSubmit={launch} className="w-full max-w-lg space-y-6">
        <div>
          <h1 className="text-4xl font-semibold tracking-tight">Akira</h1>
          <p className="text-neutral-400 mt-1">
            Calls the company and negotiates on your behalf.
          </p>
        </div>

        <label className="block space-y-1.5">
          <span className="text-sm text-neutral-400">Number to call</span>
          <input
            required
            value={to}
            onChange={(e) => setTo(e.target.value)}
            placeholder="+14155550123"
            className="w-full rounded-lg bg-neutral-900 border border-neutral-800 px-3 py-2.5
                       outline-none focus:border-neutral-600 font-mono"
          />
        </label>

        <label className="block space-y-1.5">
          <span className="text-sm text-neutral-400">What should Akira achieve?</span>
          <textarea
            required
            rows={3}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="Get the $45 late fee waived on my account."
            className="w-full rounded-lg bg-neutral-900 border border-neutral-800 px-3 py-2.5
                       outline-none focus:border-neutral-600 resize-none"
          />
        </label>

        {error && (
          <p className="text-sm text-red-400 bg-red-950/40 border border-red-900/50 rounded-lg px-3 py-2">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy}
          className="w-full rounded-lg bg-neutral-100 text-neutral-950 font-medium py-2.5
                     hover:bg-white disabled:opacity-40 transition"
        >
          {busy ? "Dialing…" : "Place call"}
        </button>

        <p className="text-xs text-neutral-600 text-center">
          Akira identifies itself as an automated assistant on every call.
        </p>
      </form>
    </main>
  );
}
