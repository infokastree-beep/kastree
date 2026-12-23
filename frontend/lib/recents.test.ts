import assert from "node:assert/strict";
import { test } from "node:test";
import { recentItemHref } from "./recents.ts";
import type { RecentItem } from "../types/index.ts";

function item(overrides: Partial<RecentItem>): RecentItem {
  return {
    entity_type: "client",
    entity_id: "c1",
    action: "client_updated",
    changed_at: "2026-12-23T00:00:00Z",
    label: "Acme",
    client_id: "c1",
    year_end_id: null,
    ...overrides,
  };
}

test("recent item hrefs use existing routes", () => {
  assert.equal(recentItemHref(item({})), "/clients/c1");
  assert.equal(
    recentItemHref(item({ entity_type: "company", entity_id: "co1", client_id: "c1" })),
    "/clients/c1",
  );
  assert.equal(
    recentItemHref(item({ entity_type: "trial_balance", entity_id: "tb1" })),
    "/dashboard/tb1",
  );
  assert.equal(
    recentItemHref(
      item({
        entity_type: "draft_version",
        entity_id: "d1",
        year_end_id: "ye1",
      }),
    ),
    "/year-ends/ye1/draft",
  );
  assert.equal(
    recentItemHref(item({ entity_type: "company", client_id: null })),
    null,
  );
});
