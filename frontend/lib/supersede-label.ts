/**
 * Labels worked out from the draft list the page already loaded.
 * Nothing is stored on the FINAL row.
 */

export type VersionRow = {
  version_number: number;
  status: string;
};

export function supersededByVersion(
  rows: readonly VersionRow[],
  row: VersionRow,
): number | null {
  if (row.status !== "final") {
    return null;
  }
  const later = rows
    .map((item) => item.version_number)
    .filter((version) => version > row.version_number);
  if (later.length === 0) {
    return null;
  }
  return Math.min(...later);
}

export function supersededLabel(version: number): string {
  return `Superseded by version ${version}`;
}
