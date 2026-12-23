/** Document view is the default. The classic layout stays one click away. */

export type WorkspaceView = "document" | "classic";

export const DOCUMENT_VIEW_KEY = "kastree.document-view.v1";

export function documentViewKey(userId: string): string {
  return `${DOCUMENT_VIEW_KEY}:${userId}`;
}

export function parseWorkspaceView(raw: string | null): WorkspaceView {
  if (raw === "classic") {
    return "classic";
  }
  return "document";
}

export function readWorkspaceView(userId: string | null | undefined): WorkspaceView {
  if (typeof window === "undefined" || userId == null || userId === "") {
    return "document";
  }
  try {
    return parseWorkspaceView(window.localStorage.getItem(documentViewKey(userId)));
  } catch {
    return "document";
  }
}

export function writeWorkspaceView(
  userId: string | null | undefined,
  view: WorkspaceView,
): void {
  if (typeof window === "undefined" || userId == null || userId === "") {
    return;
  }
  try {
    window.localStorage.setItem(documentViewKey(userId), view);
  } catch {
    // A private-mode browser still switches the layout for this visit.
  }
}

export const DOCUMENT_SECTION_ORDER = [
  "cover",
  "contents",
  "directors-info",
  "directors-report",
  "directors-responsibilities",
  "compilation",
  "income",
  "income-retained",
  "oci",
  "sofp",
  "socie",
  "cash-flow",
  "notes",
  "trading",
  "approval",
] as const;

export const STATEMENT_SECTIONS = new Set([
  "income",
  "income-retained",
  "oci",
  "sofp",
  "socie",
  "cash-flow",
  "trading",
]);

export const FACT_PREVIEW_SECTIONS = new Set([
  "cover",
  "contents",
  "directors-info",
  "directors-report",
  "directors-responsibilities",
  "compilation",
  "approval",
]);

export function documentSectionDependsOnFigures(sectionId: string): boolean {
  return STATEMENT_SECTIONS.has(sectionId) || sectionId === "notes";
}

export function isDocumentSection(sectionId: string): boolean {
  return (DOCUMENT_SECTION_ORDER as readonly string[]).includes(sectionId);
}

/** Readiness rows that decide one printed section. The worst state wins. */
export function readinessIdsForDocument(sectionId: string): readonly string[] {
  if (sectionId === "cover" || sectionId === "contents") {
    return ["cover-and-contents"];
  }
  if (sectionId === "directors-info") {
    return ["company", "people", "cover-and-contents"];
  }
  if (sectionId === "directors-report") {
    return ["directors-report"];
  }
  if (sectionId === "directors-responsibilities" || sectionId === "approval") {
    return ["responsibilities-and-approval"];
  }
  if (sectionId === "compilation") {
    return ["practice"];
  }
  if (STATEMENT_SECTIONS.has(sectionId)) {
    return ["statements"];
  }
  if (sectionId === "notes") {
    return ["notes", "policies", "particulars"];
  }
  return [];
}

export type ReadinessLike = {
  id: string;
  state: "blocker" | "needs input" | "complete";
};

const STATE_RANK = {
  blocker: 3,
  "needs input": 2,
  complete: 1,
} as const;

export function documentSectionState(
  sectionId: string,
  sections: readonly ReadinessLike[],
): "blocker" | "needs input" | "complete" | null {
  const ids = readinessIdsForDocument(sectionId);
  if (ids.length === 0) {
    return null;
  }
  let worst: "blocker" | "needs input" | "complete" | null = null;
  for (const id of ids) {
    const row = sections.find((section) => section.id === id);
    if (row == null) {
      continue;
    }
    if (worst == null || STATE_RANK[row.state] > STATE_RANK[worst]) {
      worst = row.state;
    }
  }
  return worst;
}

export function documentSidebarAgrees(
  rows: readonly { id: string; state: string | null }[],
  sections: readonly ReadinessLike[],
): boolean {
  return rows.every(
    (row) => row.state === documentSectionState(row.id, sections),
  );
}

export function documentSectionHref(
  yearEndId: string,
  sectionId: string,
  note?: string | null,
): string {
  const params = new URLSearchParams({ section: sectionId });
  if (note) {
    params.set("note", note);
  }
  return `/year-ends/${yearEndId}/draft?${params.toString()}`;
}

/** Classic Fix targets open the printed section that holds those facts. */
export type FigureBlockCheck = {
  code: string;
  passed: boolean;
  message: string;
};

export type FigureBlockReadiness = {
  id: string;
  label: string;
  blocker_codes: readonly string[];
  fix: { section: string; note?: string | null; anchor?: string | null };
};

export type FigureBlockNotice = {
  reasons: string[];
  fixLabel: string;
  fix: { section: string; note?: string | null; anchor?: string | null };
};

/** Why a figure section cannot render, and the readiness Fix for that row. */
export function figureBlockNotice(
  sectionId: string,
  readiness: readonly FigureBlockReadiness[],
  checks: readonly FigureBlockCheck[],
  buildError: string | null,
): FigureBlockNotice {
  const readinessId = sectionId === "notes" ? "notes" : "statements";
  const row = readiness.find((section) => section.id === readinessId);
  const codes = new Set(row?.blocker_codes ?? []);
  const reasons = checks
    .filter((check) => !check.passed && codes.has(check.code))
    .map((check) => check.message);
  if (reasons.length === 0 && buildError) {
    reasons.push(buildError);
  }
  if (reasons.length === 0) {
    reasons.push(
      "The statement figures are not ready, so this section cannot be shown.",
    );
  }
  return {
    reasons,
    fixLabel: row?.label ?? (sectionId === "notes" ? "Notes" : "Statements"),
    fix: row?.fix ?? { section: sectionId === "notes" ? "notes" : "sofp" },
  };
}

export function documentSectionForFix(section: string): string {
  if (section === "company-details") {
    return "directors-info";
  }
  if (section === "signatories") {
    return "approval";
  }
  if (section === "disclosures") {
    return "notes";
  }
  return section;
}
