"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/hooks/useAuth";
import { apiFetch } from "@/lib/api";
import { recentItemHref } from "@/lib/recents";
import { formatDateTime } from "@/lib/utils";
import type { RecentsResponse } from "@/types";

export function RecentsList() {
  const { getToken } = useAuth();
  const recentsQuery = useQuery({
    queryKey: ["recents"],
    queryFn: () => apiFetch<RecentsResponse>("/recents", { getToken }),
  });

  if (recentsQuery.isLoading) {
    return <p className="text-sm text-stone-600">Loading recents…</p>;
  }

  if (recentsQuery.error) {
    return (
      <p className="rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
        {recentsQuery.error instanceof Error
          ? recentsQuery.error.message
          : "Failed to load recents"}
      </p>
    );
  }

  const note =
    recentsQuery.data?.note ??
    "This list shows items you changed, not items you only opened.";
  const items = recentsQuery.data?.items ?? [];

  return (
    <section className="space-y-3">
      <div>
        <h2 className="text-lg font-semibold tracking-tight">Recents</h2>
        <p className="mt-1 text-sm text-stone-600">{note}</p>
      </div>
      {items.length === 0 ? (
        <p className="rounded border border-stone-200 bg-white px-4 py-4 text-sm text-stone-600">
          Nothing you have changed yet.
        </p>
      ) : (
        <ul className="divide-y divide-stone-100 rounded border border-stone-200 bg-white">
          {items.map((item) => {
            const href = recentItemHref(item);
            const body = (
              <>
                <span className="font-medium">{item.label}</span>
                <span className="text-stone-600">
                  {formatDateTime(item.changed_at)}
                </span>
              </>
            );
            return (
              <li key={`${item.entity_type}:${item.entity_id}`}>
                {href ? (
                  <Link
                    href={href}
                    className="flex flex-wrap items-baseline justify-between gap-2 px-3 py-2 hover:bg-stone-50"
                  >
                    {body}
                  </Link>
                ) : (
                  <div className="flex flex-wrap items-baseline justify-between gap-2 px-3 py-2">
                    {body}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
