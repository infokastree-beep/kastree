"use client";

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/hooks/useAuth";
import { ApiError, apiFetch } from "@/lib/api";
import { UNREVIEWED_WORDING_BANNER } from "@/lib/statutory-gate";

type NarrativeSection = {
  section_id: string;
  generated: string;
  body: string;
  edited: boolean;
  row_version: number;
  editable: boolean;
  digit_flag: boolean;
  carried_notice: string | null;
};

type NarrativePage = {
  draft_id: string | null;
  writable: boolean;
  sections: NarrativeSection[];
  wording_banner: string;
};

type HistoryRow = {
  id: string;
  section_id: string;
  action: "edit" | "reset";
  previous_text: string | null;
  new_text: string | null;
  changed_by: string | null;
  changed_at: string;
};

function sectionsForView(
  page: NarrativePage | undefined,
  sectionId: string,
  noteId: string | null,
): NarrativeSection[] {
  if (page == null) {
    return [];
  }
  if (sectionId === "notes") {
    if (noteId) {
      return page.sections.filter((row) => row.section_id === `notes:${noteId}`);
    }
    return page.sections.filter((row) => row.section_id.startsWith("notes:"));
  }
  return page.sections.filter((row) => row.section_id === sectionId);
}

export function NarrativeEditor({
  yearEndId,
  sectionId,
  noteId,
  canEdit,
}: {
  yearEndId: string;
  sectionId: string;
  noteId: string | null;
  canEdit: boolean;
}) {
  const { getToken } = useAuth();
  const queryClient = useQueryClient();
  const pageQuery = useQuery({
    queryKey: ["narrative", yearEndId],
    queryFn: () =>
      apiFetch<NarrativePage>(`/year-ends/${yearEndId}/narrative`, { getToken }),
  });
  const rows = sectionsForView(pageQuery.data, sectionId, noteId);
  if (pageQuery.isError) {
    return (
      <p className="text-sm text-red-800" data-testid="narrative-error">
        {pageQuery.error instanceof Error
          ? pageQuery.error.message
          : "Narrative wording could not be loaded."}
      </p>
    );
  }
  if (rows.length === 0) {
    return null;
  }
  return (
    <section className="space-y-4" data-testid="narrative-editor">
      <p className="text-sm text-ink" data-testid="narrative-wording-banner">
        {pageQuery.data?.wording_banner ?? UNREVIEWED_WORDING_BANNER}
      </p>
      {rows.map((row) => (
        <NarrativeSectionEditor
          key={`${row.section_id}-${row.row_version}-${row.body}`}
          yearEndId={yearEndId}
          row={row}
          canEdit={canEdit && row.editable}
          onSaved={async () => {
            await queryClient.invalidateQueries({ queryKey: ["narrative", yearEndId] });
            await queryClient.invalidateQueries({
              queryKey: ["statutory-preview", yearEndId],
            });
            await queryClient.invalidateQueries({
              queryKey: ["narrative-history", yearEndId, row.section_id],
            });
          }}
        />
      ))}
    </section>
  );
}

function NarrativeSectionEditor({
  yearEndId,
  row,
  canEdit,
  onSaved,
}: {
  yearEndId: string;
  row: NarrativeSection;
  canEdit: boolean;
  onSaved: () => Promise<void>;
}) {
  const { getToken } = useAuth();
  const [text, setText] = useState(row.body);
  const [confirmDigits, setConfirmDigits] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const historyQuery = useQuery({
    queryKey: ["narrative-history", yearEndId, row.section_id],
    queryFn: () =>
      apiFetch<HistoryRow[]>(
        `/year-ends/${yearEndId}/narrative/history?section_id=${encodeURIComponent(row.section_id)}`,
        { getToken },
      ),
    enabled: showHistory,
  });

  useEffect(() => {
    setText(row.body);
    setConfirmDigits(false);
  }, [row.body, row.row_version]);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await apiFetch(`/year-ends/${yearEndId}/narrative`, {
        method: "PUT",
        getToken,
        body: JSON.stringify({
          section_id: row.section_id,
          body: text,
          row_version: row.row_version,
          confirm_digits: confirmDigits,
        }),
      });
      await onSaved();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "The wording was not saved.");
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    setBusy(true);
    setError(null);
    try {
      await apiFetch(`/year-ends/${yearEndId}/narrative/reset`, {
        method: "POST",
        getToken,
        body: JSON.stringify({
          section_id: row.section_id,
          row_version: row.row_version,
        }),
      });
      await onSaved();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "The wording was not reset.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 rounded-md border border-line p-3" data-testid={`narrative-${row.section_id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-ink">{row.section_id}</h3>
        {row.edited ? (
          <span className="text-xs font-semibold text-ink" data-testid="narrative-edited">
            Edited
          </span>
        ) : null}
      </div>
      {row.carried_notice ? (
        <p className="text-sm text-ink" data-testid="narrative-carried">
          {row.carried_notice}
        </p>
      ) : null}
      <textarea
        className="min-h-32 w-full rounded-md border border-line bg-surface px-3 py-2 text-sm text-ink"
        value={text}
        disabled={!canEdit || busy}
        onChange={(event) => setText(event.target.value)}
        data-testid="narrative-body"
      />
      {row.digit_flag || /\d/.test(text) ? (
        <label className="flex items-start gap-2 text-sm text-ink">
          <input
            type="checkbox"
            checked={confirmDigits}
            disabled={!canEdit || busy}
            onChange={(event) => setConfirmDigits(event.target.checked)}
          />
          This wording contains a figure. Confirm it. Amounts stay on the statements.
        </label>
      ) : null}
      {canEdit ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="rounded-md border border-line px-3 py-2 text-sm font-semibold text-ink disabled:opacity-50"
            disabled={busy}
            onClick={() => void save()}
          >
            Save wording
          </button>
          {row.edited ? (
            <button
              type="button"
              className="rounded-md border border-line px-3 py-2 text-sm font-semibold text-ink disabled:opacity-50"
              disabled={busy}
              onClick={() => void reset()}
              data-testid="narrative-reset"
            >
              Reset to generated
            </button>
          ) : null}
        </div>
      ) : null}
      <button
        type="button"
        className="text-sm font-semibold text-ink"
        onClick={() => setShowHistory((open) => !open)}
        data-testid="narrative-history-toggle"
      >
        {showHistory ? "Hide history" : "Change history"}
      </button>
      {showHistory ? (
        <ol className="space-y-2" data-testid="narrative-history">
          {(historyQuery.data ?? []).map((item) => (
            <li key={item.id} className="text-sm text-ink-secondary">
              <p>
                {item.action === "reset" ? "Reset to generated" : "Edited"} by{" "}
                {item.changed_by ?? "a former user"} on{" "}
                {new Date(item.changed_at).toLocaleString("en-IE")}.
              </p>
              {item.previous_text ? <p>Previous: {item.previous_text}</p> : null}
              {item.new_text ? <p>New: {item.new_text}</p> : null}
            </li>
          ))}
        </ol>
      ) : null}
      {error ? (
        <p className="text-sm text-red-800" data-testid="narrative-save-error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
