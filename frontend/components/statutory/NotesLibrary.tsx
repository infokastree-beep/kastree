"use client";

import { useEffect, useState } from "react";
import { groupByNoteClass, NOTE_CLASS_ORDER } from "@/lib/section-preview";
import type { NoteLibraryRow } from "@/lib/note-library";

export function NotesLibrary({
  rows,
  canEdit,
  busy,
  onAction,
}: {
  rows: readonly NoteLibraryRow[];
  canEdit: boolean;
  busy: boolean;
  onAction: (
    blockId: string,
    action: "omit" | "restore" | "add" | "remove",
    amount?: string,
    name?: string,
  ) => Promise<void>;
}) {
  const locked = busy || !canEdit;
  const groups = groupByNoteClass(rows, NOTE_CLASS_ORDER);
  return (
    <section className="space-y-3" data-testid="statutory-note-library">
      <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-soft">
        Notes library
      </h2>
      {groups.map((group) => (
        <section
          key={group.id}
          className="space-y-2"
          data-testid={`statutory-library-class-${group.id}`}
        >
          <h3 className="text-sm font-semibold text-ink">{group.label}</h3>
          <ul className="space-y-2">
            {group.items.map((row) => (
              <li
                key={row.block_id}
                className="space-y-2 rounded-md border border-line bg-surface-elevated px-4 py-3"
                data-testid={`statutory-note-${row.block_id}`}
              >
                <p className="text-sm font-semibold text-ink">
                  <span className="mr-2 text-xs font-semibold uppercase tracking-[0.08em] text-soft">
                    {row.kind}
                  </span>
                  {row.title}
                </p>
                <p className="text-sm text-ink-secondary">{row.sentence}</p>
                {row.block_id === "N7_RPT" ? (
                  <ControllingParty
                    posted={row.posted_name ?? ""}
                    locked={locked}
                    onSave={(party) => {
                      void onAction(row.block_id, "add", undefined, party);
                    }}
                  />
                ) : null}
                {row.block_id === "defined_contribution_pension" &&
                (row.can_add || row.can_remove) ? (
                  <PensionCharge
                    posted={row.posted_amount ?? ""}
                    locked={locked}
                    alreadyAdded={row.can_remove}
                    onSave={(amount) => {
                      void onAction(row.block_id, "add", amount);
                    }}
                  />
                ) : null}
                <div className="flex flex-wrap gap-2">
                  {row.can_omit ? (
                    <button
                      type="button"
                      disabled={locked}
                      className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                      onClick={() => void onAction(row.block_id, "omit")}
                    >
                      Omit as immaterial
                    </button>
                  ) : null}
                  {row.can_restore ? (
                    <button
                      type="button"
                      disabled={locked}
                      className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                      onClick={() => void onAction(row.block_id, "restore")}
                    >
                      Put it back
                    </button>
                  ) : null}
                  {row.can_add &&
                  row.block_id !== "defined_contribution_pension" ? (
                    <button
                      type="button"
                      disabled={locked}
                      className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                      onClick={() => void onAction(row.block_id, "add")}
                    >
                      Add this block
                    </button>
                  ) : null}
                  {row.can_remove ? (
                    <button
                      type="button"
                      disabled={locked}
                      className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                      onClick={() => void onAction(row.block_id, "remove")}
                    >
                      Remove the addition
                    </button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </section>
  );
}

function ControllingParty({
  posted,
  locked,
  onSave,
}: {
  posted: string;
  locked: boolean;
  onSave: (name: string) => void;
}) {
  const [name, setName] = useState(posted);
  useEffect(() => {
    setName(posted);
  }, [posted]);
  return (
    <div className="space-y-2">
      <label className="block text-sm text-ink" htmlFor="controlling-party-name">
        Controlling party
        <input
          id="controlling-party-name"
          disabled={locked}
          value={name}
          onChange={(event) => setName(event.target.value)}
          className="mt-1 block w-full max-w-md rounded-md border border-line bg-surface px-3 py-1.5 text-sm text-ink disabled:opacity-50"
          data-testid="controlling-party-name"
        />
      </label>
      <p className="text-sm text-ink-secondary">Leave blank for the directors.</p>
      <button
        type="button"
        disabled={locked}
        className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
        onClick={() => onSave(name)}
      >
        Save the name
      </button>
    </div>
  );
}

function PensionCharge({
  posted,
  locked,
  alreadyAdded,
  onSave,
}: {
  posted: string;
  locked: boolean;
  alreadyAdded: boolean;
  onSave: (amount: string) => void;
}) {
  const [amount, setAmount] = useState(posted);
  useEffect(() => {
    setAmount(posted);
  }, [posted]);
  return (
    <div className="space-y-2">
      <label
        className="block text-sm text-ink"
        htmlFor="defined-contribution-pension-charge"
      >
        Pension charge for the period
        <input
          id="defined-contribution-pension-charge"
          inputMode="decimal"
          disabled={locked}
          value={amount}
          onChange={(event) => setAmount(event.target.value)}
          className="mt-1 block w-full max-w-xs rounded-md border border-line bg-surface px-3 py-1.5 text-sm text-ink disabled:opacity-50"
          data-testid="defined-contribution-pension-charge"
        />
      </label>
      <p className="text-sm text-ink-secondary">
        The charge the practice has posted. Kastree does not calculate it.
      </p>
      {alreadyAdded ? (
        <button
          type="button"
          disabled={locked || amount.trim() === ""}
          className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
          onClick={() => onSave(amount)}
        >
          Save the charge
        </button>
      ) : (
        <button
          type="button"
          disabled={locked}
          className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
          onClick={() => onSave(amount)}
        >
          Add this block
        </button>
      )}
    </div>
  );
}
