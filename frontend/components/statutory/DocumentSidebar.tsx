"use client";

import type { PreviewChild } from "@/lib/section-preview";
import { documentSectionState, type ReadinessLike } from "@/lib/document-view";

export type DocumentNavRow = {
  id: string;
  label: string;
  children?: readonly PreviewChild[];
};

function statusLabel(
  state: "blocker" | "needs input" | "complete" | null,
): string | null {
  if (state === "complete") {
    return "Complete";
  }
  if (state === "blocker") {
    return "Blocker";
  }
  if (state === "needs input") {
    return "Needs input";
  }
  return null;
}

export function DocumentSidebar({
  rows,
  readiness,
  activeId,
  activeChildId,
  onSelect,
  onSelectChild,
}: {
  rows: readonly DocumentNavRow[];
  readiness: readonly ReadinessLike[];
  activeId: string;
  activeChildId: string | null;
  onSelect: (sectionId: string) => void;
  onSelectChild: (sectionId: string, childId: string) => void;
}) {
  return (
    <nav
      aria-label="Document sections"
      data-testid="statutory-document-sidebar"
      className="w-64 shrink-0"
    >
      <ul className="space-y-1">
        {rows.map((row) => {
          const state = documentSectionState(row.id, readiness);
          const active = row.id === activeId;
          return (
            <li key={row.id}>
              <button
                type="button"
                data-testid={`statutory-document-section-${row.id}`}
                data-state={state ?? ""}
                aria-current={active ? "page" : undefined}
                onClick={() => onSelect(row.id)}
                className={`w-full rounded-md px-3 py-2 text-left text-sm ${
                  active
                    ? "bg-accent font-semibold text-accent-foreground"
                    : "text-ink hover:bg-surface-elevated"
                }`}
              >
                <span className="block">{row.label}</span>
                {statusLabel(state) ? (
                  <span
                    className="block text-[10px] uppercase tracking-[0.08em]"
                    data-testid={`statutory-document-status-${row.id}`}
                  >
                    {statusLabel(state)}
                  </span>
                ) : null}
              </button>
              {row.id === "notes" && (row.children?.length ?? 0) > 0 ? (
                <ul className="mb-1 space-y-0.5 pl-4">
                  {row.children?.map((child) => {
                    const current =
                      activeId === "notes" && child.id === activeChildId;
                    return (
                      <li key={child.id}>
                        <button
                          type="button"
                          data-testid={`statutory-document-note-${child.anchor}`}
                          aria-current={current ? "true" : undefined}
                          onClick={() => onSelectChild("notes", child.id)}
                          className={`w-full rounded-md px-3 py-1.5 text-left text-xs ${
                            current
                              ? "bg-accent font-semibold text-accent-foreground"
                              : "text-ink-secondary hover:bg-surface-elevated"
                          }`}
                        >
                          {child.number != null
                            ? `${child.number}. ${child.label}`
                            : child.label}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
      <div className="mt-4 space-y-1 border-t border-line pt-3">
        <button
          type="button"
          data-testid="statutory-document-review"
          onClick={() => onSelect("review")}
          className="w-full rounded-md px-3 py-2 text-left text-sm text-ink hover:bg-surface-elevated"
        >
          Review and finalise
        </button>
        <button
          type="button"
          data-testid="statutory-document-pdf"
          onClick={() => onSelect("draft-pdf")}
          className="w-full rounded-md px-3 py-2 text-left text-sm text-ink hover:bg-surface-elevated"
        >
          PDF
        </button>
        <button
          type="button"
          data-testid="statutory-document-word"
          onClick={() => onSelect("draft-word")}
          className="w-full rounded-md px-3 py-2 text-left text-sm text-ink hover:bg-surface-elevated"
        >
          Word
        </button>
      </div>
    </nav>
  );
}
