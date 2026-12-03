"use client";

import { useState } from "react";
import { ApiError, apiFetch } from "@/lib/api";

export function SetPeriodStartForm({
  tbId,
  getToken,
  onRecorded,
}: {
  tbId: string;
  getToken: () => Promise<string | null>;
  onRecorded: () => void;
}) {
  const [periodStart, setPeriodStart] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(): Promise<void> {
    setError(null);
    setBusy(true);
    try {
      await apiFetch(`/trial-balances/${tbId}/period-start`, {
        method: "POST",
        getToken,
        body: JSON.stringify({ period_start: periodStart }),
      });
      onRecorded();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="mt-2 flex flex-wrap items-end gap-2"
      data-testid="set-period-start"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <label className="flex flex-col gap-1 text-sm text-ink">
        Period start
        <input
          type="date"
          required
          value={periodStart}
          disabled={busy}
          className="rounded border border-line px-2 py-1"
          data-testid="set-period-start-date"
          onChange={(event) => setPeriodStart(event.target.value)}
        />
      </label>
      <button
        type="submit"
        className="rounded bg-stone-900 px-3 py-2 text-sm text-white"
        disabled={busy || periodStart === ""}
      >
        Set period start
      </button>
      {error ? <p className="w-full text-sm text-red-800">{error}</p> : null}
    </form>
  );
}
