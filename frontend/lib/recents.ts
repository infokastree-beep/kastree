/** Navigation for a Recents row. Existing routes only. */

import type { RecentItem } from "@/types";

export function recentItemHref(item: RecentItem): string | null {
  if (item.entity_type === "client") {
    return `/clients/${item.entity_id}`;
  }
  if (item.entity_type === "company" && item.client_id) {
    return `/clients/${item.client_id}`;
  }
  if (item.entity_type === "trial_balance") {
    return `/dashboard/${item.entity_id}`;
  }
  if (
    (item.entity_type === "year_end" || item.entity_type === "draft_version") &&
    item.year_end_id
  ) {
    return `/year-ends/${item.year_end_id}/draft`;
  }
  return null;
}
