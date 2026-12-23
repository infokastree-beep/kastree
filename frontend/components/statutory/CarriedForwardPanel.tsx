"use client";

import { useEffect, useState } from "react";
import { useAuth } from "@/hooks/useAuth";
import { ApiError, apiFetch } from "@/lib/api";

type CarriedItem = {
  key: string;
  section: string;
  label: string;
  narrative: boolean;
  state: string;
  wording_notice: string | null;
};

type CarriedForwardPage = {
  version: number | null;
  items: CarriedItem[];
  not_carried: string[];
};

export function CarriedForwardPanel({
  yearEndId,
  canConfirm,
}: {
  yearEndId: string;
  canConfirm: boolean;
}) {
  const { getToken } = useAuth();
  const [page, setPage] = useState<CarriedForwardPage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void apiFetch<CarriedForwardPage>(`/year-ends/${yearEndId}/carried-forward`, {
      getToken,
    })
      .then((body) => {
        if (!cancelled) {
          setPage(body);
        }
      })
      .catch((caught: unknown) => {
        if (!cancelled) {
          setError(
            caught instanceof ApiError
              ? caught.message
              : "Carried facts could not be loaded.",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [getToken, yearEndId]);

  if (page === null || page.version === null) {
    return error ? <p className="text-sm text-red-800">{error}</p> : null;
  }

  async function confirm(key: string): Promise<void> {
    setError(null);
    try {
      const next = await apiFetch<CarriedForwardPage>(
        `/year-ends/${yearEndId}/carried-forward/confirm`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({ key }),
        },
      );
      setPage(next);
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "That carried fact could not be confirmed.",
      );
    }
  }

  return (
    <section className="space-y-3" data-testid="carried-forward">
      <h2 className="text-sm font-semibold text-ink">Carried from last year</h2>
      {error ? <p className="text-sm text-red-800">{error}</p> : null}
      <ul className="space-y-2">
        {page.items.map((item) => (
          <li key={item.key} className="text-sm text-ink">
            <a
              className="underline"
              href={`/year-ends/${yearEndId}/draft?section=${encodeURIComponent(item.section)}`}
            >
              {item.label}
            </a>
            {item.wording_notice ? <span> — {item.wording_notice}</span> : null}
            <span> ({item.state})</span>
            {canConfirm && item.state === "unconfirmed" ? (
              <button
                type="button"
                className="ml-2 underline"
                onClick={() => void confirm(item.key)}
              >
                Confirm
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      <h3 className="text-sm font-semibold text-ink">Not carried</h3>
      <ul className="list-disc pl-5 text-sm text-ink">
        {page.not_carried.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </section>
  );
}
