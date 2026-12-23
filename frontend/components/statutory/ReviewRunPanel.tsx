"use client";

import Link from "next/link";
import { useState } from "react";
import { apiFetch } from "@/lib/api";
import {
  documentSectionForFix,
  documentSectionHref,
} from "@/lib/document-view";

type ReviewFix = {
  section: string;
  note?: string | null;
  anchor?: string | null;
};

type ReviewResult = {
  id: string;
  group: "arithmetic" | "agreement" | "disclosures";
  status: "pass" | "notice" | "blocker";
  title: string;
  detail: string;
  working: { label: string; amount: string }[];
  sum: string | null;
  difference: string | null;
  how_to: string | null;
  example: string | null;
  wording_status: string | null;
  fix: ReviewFix | null;
};

type ReviewChecksPayload = {
  last_run: { ran_by: string | null; ran_at: string | null };
  results: ReviewResult[];
  wording_banner: string;
};

const GROUPS: { id: ReviewResult["group"]; label: string }[] = [
  { id: "arithmetic", label: "Arithmetic" },
  { id: "agreement", label: "Agreement" },
  { id: "disclosures", label: "Disclosures" },
];

function statusLabel(status: ReviewResult["status"]): string {
  if (status === "pass") {
    return "Pass";
  }
  if (status === "notice") {
    return "Notice";
  }
  return "Blocker";
}

function fixHref(yearEndId: string, fix: ReviewFix): string {
  const section = documentSectionForFix(fix.section);
  const href = documentSectionHref(yearEndId, section, fix.note);
  return fix.anchor ? `${href}#${fix.anchor}` : href;
}

export function ReviewRunPanel({
  yearEndId,
  getToken,
  lastRun,
  onRan,
}: {
  yearEndId: string;
  getToken: () => Promise<string | null>;
  lastRun: { ran_by: string | null; ran_at: string | null } | null;
  onRan: (payload: ReviewChecksPayload) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<ReviewResult[] | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [shownRun, setShownRun] = useState(lastRun);

  async function runChecks(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const payload = await apiFetch<ReviewChecksPayload>(
        `/year-ends/${yearEndId}/review-checks`,
        { method: "POST", getToken },
      );
      setResults(payload.results);
      setBanner(payload.wording_banner);
      setShownRun(payload.last_run);
      onRan(payload);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The review checks could not be run.");
    } finally {
      setBusy(false);
    }
  }

  const currentRun = shownRun?.ran_at ? shownRun : lastRun;
  const ranAt = currentRun?.ran_at
    ? new Date(currentRun.ran_at).toLocaleString("en-IE")
    : null;

  return (
    <section
      className="space-y-3 rounded-md border border-line p-4"
      data-testid="statutory-review-run"
    >
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          data-testid="statutory-review-run-button"
          className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink"
          disabled={busy}
          onClick={() => {
            void runChecks();
          }}
        >
          {busy ? "Running review checks…" : "Run review checks"}
        </button>
        <p className="text-sm text-ink-secondary" data-testid="statutory-review-last-run">
          {ranAt
            ? `Last run by ${currentRun?.ran_by ?? "a former user"} on ${ranAt}.`
            : "Review checks have not been run yet."}
        </p>
      </div>
      {error ? (
        <p className="text-sm text-red-800" data-testid="statutory-review-run-error">
          {error}
        </p>
      ) : null}
      {results ? (
        <div className="space-y-4" data-testid="statutory-review-results">
          {banner ? (
            <p className="text-sm text-ink-secondary" data-testid="statutory-review-wording">
              {banner}
            </p>
          ) : null}
          {GROUPS.map((group) => {
            const rows = results.filter((row) => row.group === group.id);
            return (
              <section key={group.id} data-testid={`statutory-review-group-${group.id}`}>
                <h2 className="text-sm font-semibold text-ink">{group.label}</h2>
                <ul className="mt-2 space-y-3">
                  {rows.map((row) => (
                    <li
                      key={row.id}
                      className="text-sm"
                      data-testid={`statutory-review-result-${row.id}`}
                      data-status={row.status}
                    >
                      <p>
                        <span className="mr-2 text-[10px] font-semibold uppercase tracking-[0.08em]">
                          {statusLabel(row.status)}
                        </span>
                        <span className="font-medium text-ink">{row.title}</span>
                      </p>
                      <p className="text-ink-secondary">{row.detail}</p>
                      {row.working.length > 0 ? (
                        <table className="mt-1 w-full text-left text-xs">
                          <tbody>
                            {row.working.map((line) => (
                              <tr key={`${row.id}-${line.label}`}>
                                <td>{line.label}</td>
                                <td>{line.amount}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      ) : null}
                      {row.sum ? <p>Sum {row.sum}</p> : null}
                      {row.difference ? <p>Difference {row.difference}</p> : null}
                      {row.how_to ? <p>{row.how_to}</p> : null}
                      {row.example ? (
                        <p>
                          Example: {row.example}
                          {row.wording_status === "reviewer-to-confirm"
                            ? " Reviewer to confirm."
                            : ""}
                        </p>
                      ) : null}
                      {row.fix && row.status !== "pass" ? (
                        <Link
                          href={fixHref(yearEndId, row.fix)}
                          className="text-sm font-medium text-accent underline-offset-2 hover:underline"
                        >
                          Fix
                        </Link>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}
