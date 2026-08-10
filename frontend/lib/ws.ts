export const API = process.env.NEXT_PUBLIC_API ?? "http://localhost:8001";
const WS = API.replace(/^http/, "ws");

export type CallEvent = {
  t: number;
  kind: string;
  text?: string;
  name?: string;
  arguments?: string;
  result?: unknown;
  status?: string;
  digits?: string;
  reason?: string;
  audio_end_ms?: number;
  message?: string;
  item_id?: string;
  call?: CallSnapshot;
};

export type CallSnapshot = {
  call_id: string;
  to_number: string;
  goal: string;
  call_sid: string | null;
  status: string;
  events: CallEvent[];
};

/** Subscribe to a call's dashboard feed. Returns an unsubscribe function. */
export function subscribe(callId: string, onEvent: (e: CallEvent) => void): () => void {
  const socket = new WebSocket(`${WS}/ws/dashboard/${callId}`);
  socket.onmessage = (m) => onEvent(JSON.parse(m.data) as CallEvent);
  return () => socket.close();
}

export async function startCall(to: string, goal: string): Promise<CallSnapshot> {
  const res = await fetch(`${API}/calls`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ to, goal, mode: "ai" }),
  });
  if (!res.ok) throw new Error((await res.text()) || "call failed");
  return res.json();
}

export async function hangup(callId: string): Promise<void> {
  await fetch(`${API}/calls/${callId}/hangup`, { method: "POST" });
}
