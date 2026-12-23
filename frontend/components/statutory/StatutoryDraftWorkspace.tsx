"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/hooks/useAuth";
import { ApiError, apiFetch } from "@/lib/api";
import { downloadDraftPdf, pdfBlockReason } from "@/lib/draft-pdf";
import { WORD_PROGRESS_LABEL, downloadDraftWord } from "@/lib/draft-word";
import { messageFromPdfBody } from "@/lib/workspace-load-error";
import {
  ApprovalDetailsForm,
  CompanyDetailsForm,
  type ApprovalWrite,
  type CompanyDetails,
  type CompanyDetailsWrite,
} from "@/components/statutory/CompanyDetailsForm";
import { CompilationDetailsForm } from "@/components/statutory/CompilationDetailsForm";
import { DirectorsResponsibilitiesPanel } from "@/components/statutory/DirectorsResponsibilitiesPanel";
import {
  DirectorsReportForm,
  PrincipalActivityPanel,
  type DirectorsReportWrite,
} from "@/components/statutory/DirectorsReportForm";
import {
  ParticularsForm,
  type ParticularsWrite,
} from "@/components/statutory/ParticularsForm";
import { DraftList } from "@/components/statutory/DraftList";
import { CarriedForwardPanel } from "@/components/statutory/CarriedForwardPanel";
import { StartNextYear } from "@/components/statutory/StartNextYear";
import { PriorYearComparatives } from "@/components/statutory/PriorYearComparatives";
import {
  ReportSetupForm,
  type ReportSetup,
  type ReportSetupWrite,
} from "@/components/statutory/ReportSetupForm";
import { DisclosureGroups } from "@/components/statutory/DisclosureGroups";
import { NotesLibrary } from "@/components/statutory/NotesLibrary";
import type { NoteLibraryRow, StatementLineSplit } from "@/lib/note-library";
import { FinaliseDraft } from "@/components/statutory/FinaliseDraft";
import { KeyFiguresCard } from "@/components/statutory/KeyFiguresCard";
import { ReviewChecks } from "@/components/statutory/ReviewChecks";
import { blockingFailureCount, fixHref, severityTag } from "@/lib/dashboard-groups";
import { formatStoredAmount } from "@/lib/currency";
import type { DisclosureQuestion } from "@/lib/disclosure-groups";
import {
  currencyCodeFromNotice,
  finaliseFailureMessage,
  pdfDownloadLabel,
  requestIdFromBody,
  statusPillLabel,
  wordDownloadLabel,
  type DraftStatusView,
} from "@/lib/finalise-status";
import { SectionPreview } from "@/components/statutory/SectionPreview";
import { SectionsSetup } from "@/components/statutory/SectionsSetup";
import { StatutoryLoadError } from "@/components/statutory/StatutoryLoadError";
import {
  AuditExemptionClaim,
  type DirectorsConfirmations,
} from "@/components/statutory/AuditExemptionClaim";
import { SizeInputs } from "@/components/statutory/SizeInputs";
import { TrialBalancePanel } from "@/components/statutory/TrialBalancePanel";
import { TrialBalanceSwitch } from "@/components/statutory/TrialBalanceSwitch";
import type { TrialBalancePage } from "@/lib/trial-balance-page";
import { StatutorySublineReview } from "@/components/statutory/StatutorySublineReview";
import { WorkspaceSidebar } from "@/components/statutory/WorkspaceSidebar";
import { DocumentSidebar } from "@/components/statutory/DocumentSidebar";
import { ReviewRunPanel } from "@/components/statutory/ReviewRunPanel";
import { NarrativeEditor } from "@/components/statutory/NarrativeEditor";
import {
  DOCUMENT_SECTION_ORDER,
  FACT_PREVIEW_SECTIONS,
  STATEMENT_SECTIONS,
  documentSectionDependsOnFigures,
  documentSectionForFix,
  documentSectionHref,
  figureBlockNotice,
  isDocumentSection,
  readWorkspaceView,
  writeWorkspaceView,
  type WorkspaceView,
} from "@/lib/document-view";
import { firstBlocker, readinessPlainLine } from "@/lib/readiness-labels";
import {
  scrollAnchorFor,
  showsPageNumberNote,
  type SectionOutline,
  type StatutoryPreview,
} from "@/lib/section-preview";
import { statutoryWorkspaceOpen, type StatutoryUser } from "@/lib/statutory-gate";
import { StandingWordingNotice } from "@/components/statutory/StandingWordingNotice";
import { StatutoryOptIn } from "@/components/statutory/StatutoryOptIn";
import {
  activeSection,
  sectionIsOn,
  sectionsForFramework,
  sidebarSections,
  UNBUILT_NOTICE_KEY,
  type ReportingFramework,
} from "@/lib/workspace-sections";
import {
  directorsReportNote,
  directorsReportPart,
  showCompilationForm,
  sidebarInputChildren,
  withSignatories,
  type ReadinessSection,
} from "@/lib/section-inputs";

type YearEnd = {
  id: string;
  company_id: string;
  period_start: string | null;
  period_end: string;
  pack_id: string;
  pack_version: string;
  prior_year_validated: boolean;
  first_financial_period: boolean;
  adopted_trial_balance_id: string | null;
  size_current_turnover: string | null;
  size_current_balance_sheet: string | null;
  size_current_employees: number | null;
  size_preceding_turnover: string | null;
  size_preceding_balance_sheet: string | null;
  size_preceding_employees: number | null;
  size_message: string | null;
  audit_exemption_claimed: boolean | null;
  audit_exemption_claimed_by_user_id: string | null;
  audit_exemption_claimed_at: string | null;
  audit_exemption_not_excluded: boolean | null;
  audit_exemption_no_member_notice: boolean | null;
  audit_exemption_returns_not_late: boolean | null;
  audit_exemption_conditions_by_user_id: string | null;
  audit_exemption_conditions_at: string | null;
};

type WorkingDraft = {
  draft_id: string;
  version_number: number;
  status: string;
  row_version: number;
  tb_version_id: string | null;
  mapping_notice: string | null;
  frozen: boolean;
  correction_in_progress?: boolean;
};

type DashboardCheck = {
  code: string;
  severity: string;
  passed: boolean;
  message: string;
  area?: string;
  fix?: { section: string; note?: string | null; anchor?: string | null } | null;
};

type DraftDashboard = {
  draft_id: string;
  status: string;
  row_version: number;
  traffic: "red" | "amber" | "green";
  can_finalise: boolean;
  status_view?: DraftStatusView;
  unanswered_disclosures: string[];
  unanswered_count?: number;
  blocking_count?: number;
  carried_disclosures: string[];
  disclosure_questions?: DisclosureQuestion[];
  checks: DashboardCheck[];
  adjustments_notice?: string | null;
  readiness_sections?: ReadinessSection[];
};

type StatementRow = {
  label: string;
  current: string;
  prior: string | null;
};

type StatementPack = {
  watermark: string;
  renderable: boolean;
  blocked: boolean;
  build_error: string | null;
  checks: DashboardCheck[];
  net_assets: string | null;
  profit: string | null;
  company_name: string;
  sofp: StatementRow[];
  income: StatementRow[];
  engine_turnover?: string | null;
  engine_balance_sheet_total?: string | null;
};

type AdjustmentLine = {
  nominal_code: string;
  account_name: string;
  canonical_line: string;
  debit: string;
  credit: string;
};

const EMPTY_LINE: AdjustmentLine = {
  nominal_code: "",
  account_name: "",
  canonical_line: "",
  debit: "",
  credit: "",
};

function messageFrom(error: unknown): string {
  if (error instanceof ApiError) {
    return messageFromPdfBody(error.body) ?? error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "Something went wrong";
}

function saveMessage(error: unknown, fallback: string): string {
  const text = messageFrom(error);
  if (text.trim().length === 0 || /^API \d+$/.test(text)) {
    return fallback;
  }
  return text;
}

function flagLabel(flag: string): string {
  return flag
    .toLowerCase()
    .split("_")
    .map((word) => (word.length > 0 ? word[0]!.toUpperCase() + word.slice(1) : word))
    .join(" ");
}

function ReadinessSummary({
  yearEndId,
  sections,
  readOnly,
  documentView,
}: {
  yearEndId: string;
  sections: readonly ReadinessSection[];
  readOnly: boolean;
  documentView: boolean;
}) {
  const [showDetails, setShowDetails] = useState(false);
  if (sections.length === 0) {
    return null;
  }
  const done = sections.filter((section) => section.state === "complete").length;
  const open = sections.filter((section) => section.state !== "complete");
  const next = firstBlocker(sections);
  const nextHref =
    next == null
      ? null
      : documentView
        ? `/year-ends/${yearEndId}/draft?section=${encodeURIComponent(
            documentSectionForFix(next.fix.section),
          )}${next.fix.note ? `&note=${encodeURIComponent(next.fix.note)}` : ""}`
        : fixHref(yearEndId, next.fix);
  return (
    <div
      className="mt-3 rounded-md border border-line px-3 py-2"
      data-testid="statutory-readiness-summary"
      data-readonly={readOnly ? "true" : "false"}
    >
      <p className="text-sm font-semibold text-ink" data-testid="statutory-readiness-count">
        {done} of {sections.length} sections done
      </p>
      {open.length > 0 ? (
        <ul
          className="mt-2 list-disc space-y-1 pl-5 text-sm text-ink"
          data-testid="statutory-readiness-blockers"
        >
          {open.map((section) => (
            <li key={section.id}>{readinessPlainLine(section)}</li>
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-sm text-ink-secondary">No open blockers.</p>
      )}
      {open.some((section) => section.blocker_codes.length > 0) ? (
        <button
          type="button"
          data-testid="statutory-readiness-details"
          onClick={() => setShowDetails((current) => !current)}
          className="mt-2 text-xs font-semibold text-ink-secondary underline"
        >
          {showDetails ? "Hide details" : "Details"}
        </button>
      ) : null}
      {showDetails ? (
        <ul
          className="mt-2 list-disc space-y-1 pl-5 text-xs text-ink-secondary"
          data-testid="statutory-readiness-codes"
        >
          {open.flatMap((section) =>
            section.blocker_codes.map((code) => (
              <li key={`${section.id}-${code}`}>
                {section.label}: {code}
              </li>
            )),
          )}
        </ul>
      ) : null}
      {next && nextHref && !readOnly ? (
        <Link
          href={nextHref}
          data-testid="statutory-readiness-next"
          className="mt-2 inline-flex rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink"
        >
          Next: {next.label}
        </Link>
      ) : null}
      {readOnly ? (
        <p className="mt-2 text-sm text-ink-secondary" data-testid="statutory-readiness-readonly">
          Readiness is read-only on a FINAL draft.
        </p>
      ) : null}
    </div>
  );
}

function statusViewFor(dashboard: DraftDashboard): DraftStatusView {
  if (dashboard.status_view != null) {
    return dashboard.status_view;
  }
  if (dashboard.status === "final") {
    return { lifecycle: "Final", readiness: null };
  }
  const blockers = dashboard.blocking_count ?? blockingFailureCount(dashboard.checks);
  return {
    lifecycle: "Draft",
    readiness: dashboard.can_finalise
      ? "Ready to finalise"
      : blockers === 1
        ? "1 blocker"
        : `${blockers} blockers`,
  };
}

function auditLockLabel(draft: WorkingDraft | null): string | null {
  if (draft == null) {
    return null;
  }
  if (draft.status === "final") {
    return "Locked: this draft is final";
  }
  if (draft.status === "locked") {
    return "Locked: this draft is locked";
  }
  if (draft.frozen) {
    return "Locked: this draft is frozen";
  }
  return null;
}

async function absentOn404<T>(path: string, getToken: () => Promise<string | null>): Promise<T | null> {
  try {
    return await apiFetch<T>(path, { getToken });
  } catch (caught) {
    if (caught instanceof ApiError && caught.status === 404) {
      return null;
    }
    throw caught;
  }
}

export function StatutoryDraftWorkspace({ yearEndId }: { yearEndId: string }) {
  const { getToken, isSignedIn } = useAuth();
  const queryClient = useQueryClient();
  const router = useRouter();
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [wordPreparing, setWordPreparing] = useState(false);
  const [wordError, setWordError] = useState<string | null>(null);
  const [companyError, setCompanyError] = useState<string | null>(null);
  const [companySaved, setCompanySaved] = useState<string | null>(null);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [approvalSaved, setApprovalSaved] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [particularsError, setParticularsError] = useState<string | null>(null);
  const [particularsSaved, setParticularsSaved] = useState<string | null>(null);
  const [reportSaved, setReportSaved] = useState<string | null>(null);
  const [compilationError, setCompilationError] = useState<string | null>(null);
  const [compilationSaved, setCompilationSaved] = useState<string | null>(null);
  const [sizeError, setSizeError] = useState<string | null>(null);
  const [claimError, setClaimError] = useState<string | null>(null);
  const [conditionsError, setConditionsError] = useState<string | null>(null);
  const [narration, setNarration] = useState("");
  const [lines, setLines] = useState<AdjustmentLine[]>([
    { ...EMPTY_LINE },
    { ...EMPTY_LINE },
  ]);
  const [workspaceView, setWorkspaceView] = useState<WorkspaceView>("document");

  const meQuery = useQuery({
    queryKey: ["users", "me"],
    queryFn: () => apiFetch<StatutoryUser>("/users/me", { getToken }),
    enabled: isSignedIn,
  });
  const yearEndQuery = useQuery({
    queryKey: ["year-end", yearEndId],
    queryFn: () => apiFetch<YearEnd>(`/year-ends/${yearEndId}`, { getToken }),
    enabled: isSignedIn && statutoryWorkspaceOpen(meQuery.data),
  });
  const companyCurrencyQuery = useQuery({
    queryKey: ["company-currency", yearEndQuery.data?.company_id],
    queryFn: () =>
      apiFetch<{ functional_currency: string }>(
        `/companies/${yearEndQuery.data?.company_id}`,
        { getToken },
      ),
    enabled: Boolean(yearEndQuery.data?.company_id),
  });
  const draftQuery = useQuery({
    queryKey: ["working-draft", yearEndId],
    queryFn: () =>
      absentOn404<WorkingDraft>(`/year-ends/${yearEndId}/draft`, getToken),
    enabled: yearEndQuery.isSuccess,
  });
  const draft = draftQuery.data ?? null;
  const dashboardQuery = useQuery({
    queryKey: ["draft-dashboard", yearEndId, draft?.draft_id],
    queryFn: () =>
      apiFetch<DraftDashboard>(
        `/year-ends/${yearEndId}/drafts/${draft?.draft_id}/dashboard`,
        { getToken },
      ),
    enabled: draft !== null,
  });
  const linesQuery = useQuery({
    queryKey: ["canonical-lines"],
    queryFn: () =>
      apiFetch<{ lines: string[] }>("/year-ends/canonical-lines", { getToken }),
    enabled: draft !== null && draft.status === "draft",
  });
  const yearEnd = yearEndQuery.data;
  const statementsPath =
    yearEnd?.adopted_trial_balance_id != null
      ? `/year-ends/${yearEndId}/adopted-trial-balance/statements`
      : draft?.tb_version_id != null
        ? `/year-ends/${yearEndId}/trial-balance-versions/${draft.tb_version_id}/statements`
        : null;
  const statementsQuery = useQuery({
    queryKey: ["statutory-pack", statementsPath],
    queryFn: () => apiFetch<StatementPack>(statementsPath ?? "", { getToken }),
    enabled: statementsPath !== null,
  });
  const frameworksQuery = useQuery({
    queryKey: ["reporting-frameworks"],
    queryFn: () =>
      apiFetch<{ frameworks: ReportingFramework[] }>("/year-ends/frameworks", {
        getToken,
      }),
    enabled: isSignedIn && statutoryWorkspaceOpen(meQuery.data),
  });
  const setupQuery = useQuery({
    queryKey: ["report-setup", yearEndId],
    queryFn: () =>
      apiFetch<ReportSetup>(`/year-ends/${yearEndId}/report-setup`, { getToken }),
    enabled: yearEndQuery.isSuccess,
  });
  const detailsQuery = useQuery({
    queryKey: ["company-details", yearEndId],
    queryFn: () =>
      apiFetch<CompanyDetails>(`/year-ends/${yearEndId}/company-details`, {
        getToken,
      }),
    enabled: yearEndQuery.isSuccess,
  });
  const savedFlags = setupQuery.data?.sections ?? null;
  const catalogue = withSignatories(
    sectionsForFramework(
      frameworksQuery.data?.frameworks ?? [],
      yearEndQuery.data?.pack_id ?? "",
    ).map((section) =>
      section.lock
        ? { ...section, enabled: sectionIsOn(section, savedFlags) }
        : section,
    ),
  );
  const requestedSection = searchParams.get("section");
  const documentView = workspaceView === "document";
  const openSectionId =
    documentView && (requestedSection == null || requestedSection === "")
      ? catalogue.some((section) => section.id === "cover")
        ? "cover"
        : activeSection(catalogue, requestedSection)
      : requestedSection === "approval" || requestedSection === "audit-exemption"
        ? requestedSection
        : activeSection(catalogue, requestedSection);
  const openMeta = catalogue.find((section) => section.id === openSectionId);
  const figuresReady = statementsQuery.data?.renderable === true;
  const documentFactPreview =
    documentView && FACT_PREVIEW_SECTIONS.has(openSectionId);
  const previewEnabled =
    documentFactPreview ||
    (figuresReady &&
      (openSectionId === "approval" ||
        openSectionId === "audit-exemption" ||
        (openMeta?.group === "sections" &&
          openMeta.id !== "sections-setup" &&
          openMeta.enabled !== false &&
          openMeta.built !== false)));
  const previewQuery = useQuery({
    queryKey: ["statutory-preview", yearEndId, openSectionId],
    queryFn: () =>
      apiFetch<StatutoryPreview>(
        `/year-ends/${yearEndId}/statutory-preview?section=${encodeURIComponent(openSectionId)}`,
        { getToken },
      ),
    enabled: previewEnabled,
  });
  const outlineQuery = useQuery({
    queryKey: ["statutory-outline", yearEndId],
    queryFn: () =>
      apiFetch<SectionOutline>(`/year-ends/${yearEndId}/section-outline`, {
        getToken,
      }),
    enabled: statementsQuery.data?.renderable === true,
  });
  const reviewRunQuery = useQuery({
    queryKey: ["review-checks", yearEndId],
    queryFn: () =>
      apiFetch<{
        last_run: { ran_by: string | null; ran_at: string | null };
      }>(`/year-ends/${yearEndId}/review-checks`, { getToken }),
    enabled: yearEndQuery.isSuccess,
  });
  const sectionChangesQuery = useQuery({
    queryKey: ["section-changes", yearEndId],
    queryFn: () =>
      apiFetch<{
        sections: {
          section_id: string;
          changed_by: string | null;
          changed_at: string;
          action: string;
        }[];
      }>(`/year-ends/${yearEndId}/section-changes`, { getToken }),
    enabled: yearEndQuery.isSuccess,
  });

  const forbidden = meQuery.isSuccess && !statutoryWorkspaceOpen(meQuery.data);
  const dashboard = dashboardQuery.data;
  const unbuiltMessage =
    dashboard?.checks.find(
      (check) => check.code === "V-SEC-005" && check.passed === false,
    )?.message ?? null;
  const [showUnbuiltNotice, setShowUnbuiltNotice] = useState(false);
  useEffect(() => {
    setWorkspaceView(readWorkspaceView(meQuery.data?.id));
  }, [meQuery.data?.id]);
  useEffect(() => {
    if (unbuiltMessage == null) {
      return;
    }
    try {
      if (window.localStorage.getItem(UNBUILT_NOTICE_KEY) === "shown") {
        return;
      }
      window.localStorage.setItem(UNBUILT_NOTICE_KEY, "shown");
    } catch {
      // A private-mode browser still shows the notice for this visit.
    }
    setShowUnbuiltNotice(true);
  }, [unbuiltMessage]);
  const trialBalanceQuery = useQuery({
    queryKey: ["trial-balance-page", yearEndId],
    queryFn: () =>
      apiFetch<TrialBalancePage>(`/year-ends/${yearEndId}/trial-balance`, {
        getToken,
      }),
    enabled: openSectionId === "trial-balance" && yearEndQuery.isSuccess,
  });
  const notesQuery = useQuery({
    queryKey: ["draft-notes", yearEndId, draft?.draft_id],
    queryFn: () =>
      apiFetch<{
        rows: NoteLibraryRow[];
        splits?: StatementLineSplit[];
        set_off?: string;
      }>(
        `/year-ends/${yearEndId}/drafts/${draft?.draft_id}/notes`,
        { getToken },
      ),
    enabled: openSectionId === "notes" && draft?.draft_id != null,
  });
  const writable = draft?.status === "draft" && !draft.frozen && busy === null;
  const priorYearBlocked =
    statementsQuery.data?.checks.some(
      (check) => check.code === "V-GATE-001" && !check.passed,
    ) ?? false;

  const canEditDetails =
    meQuery.data?.role === "owner" ||
    meQuery.data?.role === "admin" ||
    meQuery.data?.role === "member";
  const canRecordClaim =
    meQuery.data?.role === "owner" || meQuery.data?.role === "admin";
  const documentWritable = Boolean(canEditDetails && writable);

  async function saveCompany(next: CompanyDetailsWrite): Promise<void> {
    setCompanyError(null);
    setCompanySaved(null);
    setBusy("Saving company details…");
    try {
      const saved = await apiFetch<CompanyDetails>(
        `/year-ends/${yearEndId}/company-details`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["company-details", yearEndId], saved);
      setCompanySaved("Company details saved.");
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
    } catch (caught) {
      setCompanyError(saveMessage(caught, "Company details could not be saved."));
    } finally {
      setBusy(null);
    }
  }

  async function saveApproval(next: ApprovalWrite): Promise<void> {
    setApprovalError(null);
    setApprovalSaved(null);
    setBusy("Saving approval details…");
    try {
      const saved = await apiFetch<CompanyDetails>(
        `/year-ends/${yearEndId}/approval`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["company-details", yearEndId], saved);
      setApprovalSaved("Approval details saved.");
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
    } catch (caught) {
      setApprovalError(saveMessage(caught, "Approval details could not be saved."));
    } finally {
      setBusy(null);
    }
  }

  async function saveParticulars(next: ParticularsWrite): Promise<void> {
    setParticularsError(null);
    setParticularsSaved(null);
    setBusy("Saving particulars…");
    try {
      const saved = await apiFetch<CompanyDetails>(
        `/year-ends/${yearEndId}/particulars`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["company-details", yearEndId], saved);
      setParticularsSaved("Particulars saved.");
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
    } catch (caught) {
      setParticularsError(saveMessage(caught, "Particulars could not be saved."));
    } finally {
      setBusy(null);
    }
  }

  async function saveReport(next: DirectorsReportWrite): Promise<void> {
    setReportError(null);
    setReportSaved(null);
    setBusy("Saving the directors' report…");
    try {
      const saved = await apiFetch<CompanyDetails>(
        `/year-ends/${yearEndId}/directors-report`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["company-details", yearEndId], saved);
      setReportSaved("Directors' report saved.");
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
    } catch (caught) {
      setReportError(saveMessage(caught, "The directors' report could not be saved."));
    } finally {
      setBusy(null);
    }
  }

  async function saveCompilation(next: {
    compilation_date: string | null;
    compilation_signatory: string | null;
  }): Promise<void> {
    setCompilationError(null);
    setCompilationSaved(null);
    setBusy("Saving the compilation report…");
    try {
      const saved = await apiFetch<CompanyDetails>(
        `/year-ends/${yearEndId}/compilation-report`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["company-details", yearEndId], saved);
      setCompilationSaved("Compilation report saved.");
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({
        queryKey: ["statutory-preview", yearEndId],
      });
      await queryClient.invalidateQueries({
        queryKey: ["section-changes", yearEndId],
      });
      await queryClient.invalidateQueries({
        queryKey: ["draft-dashboard", yearEndId],
      });
    } catch (caught) {
      setCompilationError(
        saveMessage(caught, "The compilation report could not be saved."),
      );
    } finally {
      setBusy(null);
    }
  }

  async function saveReportSetup(next: ReportSetupWrite): Promise<void> {
    setError(null);
    setBusy("Saving report setup…");
    try {
      const saved = await apiFetch<ReportSetup>(
        `/year-ends/${yearEndId}/report-setup`,
        {
          method: "PUT",
          getToken,
          body: JSON.stringify(next),
        },
      );
      queryClient.setQueryData(["report-setup", yearEndId], saved);
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-outline", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function confirmCurrency(): Promise<void> {
    setError(null);
    setBusy("Confirming currency…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/currency-confirmation`, {
        method: "POST",
        getToken,
      });
      await queryClient.invalidateQueries({
        queryKey: ["draft-dashboard", yearEndId],
      });
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function resetReportSetup(scope: "sections" | "display"): Promise<void> {
    setError(null);
    setBusy("Resetting report setup…");
    try {
      const saved = await apiFetch<ReportSetup>(
        `/year-ends/${yearEndId}/report-setup/reset`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({ scope }),
        },
      );
      queryClient.setQueryData(["report-setup", yearEndId], saved);
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-outline", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  function selectSection(sectionId: string): void {
    router.replace(`/year-ends/${yearEndId}/draft?section=${sectionId}`);
  }

  async function toggleSection(sectionId: string, enabled: boolean): Promise<void> {
    const setup = setupQuery.data;
    if (setup == null) {
      return;
    }
    await saveReportSetup({
      rounding: setup.rounding,
      statement_type: setup.statement_type,
      face_dates: setup.face_dates,
      column_headers: setup.column_headers,
      sections: { ...(setup.sections ?? {}), [sectionId]: enabled },
    });
  }

  async function togglePageStart(sectionId: string, starts: boolean): Promise<void> {
    const setup = setupQuery.data;
    const section = catalogue.find((item) => item.id === sectionId);
    if (setup == null || section == null) {
      return;
    }
    const next = { ...(setup.page_starts ?? {}) };
    if (starts === (section.new_page === true)) {
      delete next[sectionId];
    } else {
      next[sectionId] = starts;
    }
    await saveReportSetup({
      rounding: setup.rounding,
      statement_type: setup.statement_type,
      face_dates: setup.face_dates,
      column_headers: setup.column_headers,
      page_starts: next,
    });
  }

  async function refreshDraft(): Promise<void> {
    await queryClient.invalidateQueries({ queryKey: ["working-draft", yearEndId] });
    await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
    await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
    await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
    await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
    await queryClient.invalidateQueries({ queryKey: ["year-end", yearEndId] });
    await queryClient.invalidateQueries({ queryKey: ["draft-notes", yearEndId] });
  }

  async function changeNoteBlock(
    blockId: string,
    action: "omit" | "restore" | "add" | "remove",
    amount?: string,
    name?: string,
    particular?: string,
    splits?: readonly StatementLineSplit[],
  ): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Saving the notes library…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/notes/library`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({
            row_version: dashboard.row_version,
            block_id: blockId,
            action,
            ...(amount !== undefined ? { amount } : {}),
            ...(name !== undefined ? { name } : {}),
            ...(particular !== undefined ? { particular } : {}),
            ...(splits !== undefined ? { splits } : {}),
          }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function answerDisclosure(flagName: string, answer: "yes" | "no"): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Saving disclosure answer…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/disclosures`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({
            row_version: dashboard.row_version,
            flag_name: flagName,
            answer,
          }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function markRemainingNo(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Saving disclosure answers…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/disclosures/mark-remaining-no`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({
            row_version: dashboard.row_version,
            confirm: true,
          }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
      throw caught;
    } finally {
      setBusy(null);
    }
  }

  async function postAdjustment(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Posting adjustment…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/adjustments`,
        {
          method: "POST",
          getToken,
          headers: { "Idempotency-Key": crypto.randomUUID() },
          body: JSON.stringify({
            row_version: dashboard.row_version,
            narration,
            lines,
          }),
        },
      );
      setNarration("");
      setLines([{ ...EMPTY_LINE }, { ...EMPTY_LINE }]);
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function lockDraft(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Locking this draft…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/drafts/${draft.draft_id}/lock`, {
        method: "POST",
        getToken,
        body: JSON.stringify({ row_version: dashboard.row_version }),
      });
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function acknowledgeMappings(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Acknowledging the current mappings…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/acknowledge-mappings`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({ row_version: dashboard.row_version }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function startNewReport(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Starting a new statutory report…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/new-report`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({ row_version: dashboard.row_version }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function newVersion(): Promise<void> {
    if (!draft || !dashboard) {
      return;
    }
    setError(null);
    setBusy("Opening the next draft version…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/new-version`,
        {
          method: "POST",
          getToken,
          body: JSON.stringify({ row_version: dashboard.row_version }),
        },
      );
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function finaliseDraft(reviewedCarriedDisclosures: boolean): Promise<string | null> {
    if (draft?.draft_id == null || dashboard == null) {
      return "This draft could not be finalised.";
    }
    setError(null);
    setBusy("Finalising…");
    try {
      await apiFetch(
        `/year-ends/${yearEndId}/drafts/${draft.draft_id}/finalise`,
        {
          method: "POST",
          getToken,
          headers: { "Idempotency-Key": crypto.randomUUID() },
          body: JSON.stringify({
            row_version: dashboard.row_version,
            reviewed_carried_disclosures: reviewedCarriedDisclosures,
          }),
        },
      );
      await queryClient.invalidateQueries({ queryKey: ["working-draft", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      return null;
    } catch (caught) {
      if (caught instanceof ApiError) {
        return finaliseFailureMessage(
          caught.status,
          messageFromPdfBody(caught.body),
          requestIdFromBody(caught.body),
        );
      }
      return finaliseFailureMessage(0, null);
    } finally {
      setBusy(null);
    }
  }

  async function recordSize(body: {
    current: { turnover: string; balance_sheet_total: string; employees: number };
    preceding: {
      turnover: string;
      balance_sheet_total: string;
      employees: number;
    } | null;
  }): Promise<void> {
    setSizeError(null);
    setBusy("Recording the size test…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/size-eligibility`, {
        method: "POST",
        getToken,
        body: JSON.stringify(body),
      });
      await queryClient.invalidateQueries({ queryKey: ["year-end", yearEndId] });
    } catch (caught) {
      setSizeError(saveMessage(caught, "The size test could not be recorded."));
    } finally {
      setBusy(null);
    }
  }

  async function recordClaim(claimed: boolean | null): Promise<void> {
    setClaimError(null);
    setBusy("Recording the audit exemption…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/audit-exemption`, {
        method: "POST",
        getToken,
        body: JSON.stringify({ claimed }),
      });
      await queryClient.invalidateQueries({ queryKey: ["year-end", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
    } catch (caught) {
      setClaimError(saveMessage(caught, "The audit exemption could not be recorded."));
    } finally {
      setBusy(null);
    }
  }

  async function recordConditions(body: DirectorsConfirmations): Promise<void> {
    setConditionsError(null);
    setBusy("Recording the directors' confirmations…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/audit-exemption-conditions`, {
        method: "POST",
        getToken,
        body: JSON.stringify(body),
      });
      await queryClient.invalidateQueries({ queryKey: ["year-end", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["draft-dashboard", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-preview", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["section-changes", yearEndId] });
      await queryClient.invalidateQueries({ queryKey: ["statutory-pack"] });
    } catch (caught) {
      setConditionsError(
        saveMessage(caught, "The directors' confirmations could not be recorded."),
      );
    } finally {
      setBusy(null);
    }
  }

  async function markFirstPeriod(): Promise<void> {
    setError(null);
    setBusy("Opening the first-period gate…");
    try {
      await apiFetch(`/year-ends/${yearEndId}/first-financial-period`, {
        method: "POST",
        getToken,
      });
      await refreshDraft();
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  const pdfReason = pdfBlockReason({
    statementsError: statementsQuery.error
      ? messageFrom(statementsQuery.error)
      : null,
    dashboardError: dashboardQuery.error ? messageFrom(dashboardQuery.error) : null,
    renderable: statementsQuery.data?.renderable ?? null,
    checks: statementsQuery.data?.checks ?? dashboard?.checks ?? [],
  });
  const pdfPath =
    yearEnd?.adopted_trial_balance_id != null
      ? `/year-ends/${yearEndId}/adopted-trial-balance/statements.pdf`
      : draft?.tb_version_id != null
        ? `/year-ends/${yearEndId}/trial-balance-versions/${draft.tb_version_id}/statements.pdf`
        : null;

  async function downloadPdf(): Promise<void> {
    if (pdfReason !== null || statementsQuery.data?.renderable !== true || pdfPath === null) {
      return;
    }
    setError(null);
    setBusy("Preparing PDF…");
    try {
      await downloadDraftPdf(pdfPath, getToken);
    } catch (caught) {
      setError(messageFrom(caught));
    } finally {
      setBusy(null);
    }
  }

  async function downloadWord(): Promise<void> {
    if (
      pdfReason !== null ||
      statementsQuery.data?.renderable !== true ||
      draft?.draft_id == null
    ) {
      return;
    }
    setWordError(null);
    setWordPreparing(true);
    try {
      await downloadDraftWord(yearEndId, draft.draft_id, getToken);
    } catch (caught) {
      setWordError(messageFrom(caught));
    } finally {
      setWordPreparing(false);
    }
  }

  function updateLine(index: number, patch: Partial<AdjustmentLine>): void {
    setLines((current) =>
      current.map((line, lineIndex) =>
        lineIndex === index ? { ...line, ...patch } : line,
      ),
    );
  }

  if (!isSignedIn) {
    return <p className="text-sm text-ink-secondary">Sign in to continue.</p>;
  }
  if (meQuery.isLoading || yearEndQuery.isLoading) {
    return <p className="text-sm text-soft">Loading the statutory workspace…</p>;
  }
  if (forbidden) {
    return (
      <div data-testid="statutory-draft-signoff">
        <StatutoryOptIn email={meQuery.data?.email} role={meQuery.data?.role} />
      </div>
    );
  }
  if (meQuery.error || yearEndQuery.error || !yearEnd) {
    return (
      <p
        className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800"
        data-testid="statutory-draft-error"
      >
        {messageFrom(meQuery.error ?? yearEndQuery.error ?? "Year end not found")}
      </p>
    );
  }

  const period =
    yearEnd.period_start != null
      ? `${yearEnd.period_start} to ${yearEnd.period_end}`
      : `period ending ${yearEnd.period_end}`;
  const sections = catalogue;
  const sectionId = openSectionId;
  const activeMeta = openMeta;
  const noteId = searchParams.get("note");
  const outlineChildren = Object.fromEntries(
    (outlineQuery.data?.sections ?? []).map((item) => [item.id, item.children]),
  );
  const readinessSections = dashboard?.readiness_sections ?? [];
  const inputChildren = sidebarInputChildren(outlineChildren, readinessSections);
  const previewChildren =
    outlineChildren[sectionId] ?? previewQuery.data?.children ?? [];
  const scrollAnchor = scrollAnchorFor(noteId, previewChildren);
  const reportNote = directorsReportNote(noteId);
  const reportPart = directorsReportPart(noteId);
  const figureBlocked =
    documentView &&
    documentSectionDependsOnFigures(sectionId) &&
    statementsQuery.data != null &&
    statementsQuery.data.renderable !== true;
  const figureNotice = figureBlocked
    ? figureBlockNotice(
        sectionId,
        readinessSections,
        dashboard?.checks ?? statementsQuery.data?.checks ?? [],
        statementsQuery.data?.build_error ?? null,
      )
    : null;
  const figureFixHref =
    figureNotice == null
      ? null
      : documentSectionHref(
          yearEndId,
          documentSectionForFix(figureNotice.fix.section),
          figureNotice.fix.note,
        ) + (figureNotice.fix.anchor ? `#${figureNotice.fix.anchor}` : "");
  const previewFrame = figureNotice != null && figureFixHref != null ? (
    <div
      className="space-y-2 rounded-md border border-line px-4 py-3"
      data-testid="statutory-figure-blocked"
    >
      <p className="text-sm text-ink">
        This section cannot be shown until the statement figures are ready.
      </p>
      {figureNotice.reasons.map((reason) => (
        <p key={reason} className="text-sm text-ink-secondary">
          {reason}
        </p>
      ))}
      <p className="text-sm text-ink">
        Fix {figureNotice.fixLabel} to show this section.{" "}
        <Link
          href={figureFixHref}
          className="font-semibold underline"
          data-testid="statutory-figure-fix"
        >
          Fix
        </Link>
      </p>
    </div>
  ) : previewQuery.data ? (
    <div className="space-y-2">
      {showsPageNumberNote(sectionId) ? (
        <p className="text-sm text-ink-secondary" data-testid="statutory-page-numbers">
          Page numbers appear in the PDF.
        </p>
      ) : null}
      <SectionPreview
        html={previewQuery.data.html}
        scrollAnchor={scrollAnchor}
        title={activeMeta?.label ?? "Statutory section"}
      />
    </div>
  ) : previewQuery.isError ? (
    <p className="text-sm text-red-800" data-testid="statutory-preview-error">
      {messageFrom(previewQuery.error)}
    </p>
  ) : previewEnabled ? (
    <p className="text-sm text-soft">Loading the section…</p>
  ) : null;

  return (
    <div className="flex items-start gap-6" data-testid="statutory-draft-workspace">
      {documentView ? (
        <DocumentSidebar
          rows={DOCUMENT_SECTION_ORDER.filter((id) => {
            if (id === "approval") {
              return true;
            }
            const meta = catalogue.find((section) => section.id === id);
            return meta != null && meta.built !== false && meta.enabled !== false;
          }).map((id) => ({
            id,
            label:
              id === "approval"
                ? "Approval"
                : (catalogue.find((section) => section.id === id)?.label ?? id),
            children: id === "notes" ? (outlineChildren.notes ?? []) : undefined,
          }))}
          readiness={readinessSections}
          activeId={sectionId}
          activeChildId={noteId}
          onSelect={selectSection}
          onSelectChild={(parentId, childId) => {
            router.replace(
              `/year-ends/${yearEndId}/draft?section=${encodeURIComponent(parentId)}&note=${encodeURIComponent(childId)}`,
            );
          }}
        />
      ) : (
        <WorkspaceSidebar
          sections={sidebarSections(sections, dashboard?.status)}
          activeId={sectionId}
          childrenBySection={inputChildren}
          activeChildId={
            sectionId === "directors-report"
              ? reportNote
              : sectionId === "compilation" && showCompilationForm(noteId)
                ? "compilation-date"
                : noteId
          }
          onSelect={selectSection}
          onSelectChild={(parentId, childId) => {
            router.replace(
              `/year-ends/${yearEndId}/draft?section=${encodeURIComponent(parentId)}&note=${encodeURIComponent(childId)}`,
            );
          }}
        />
      )}
      <div className="min-w-0 flex-1 space-y-6">
      <div className="space-y-3">
      <StandingWordingNotice place="workspace-header" />
      {draft?.correction_in_progress ? (
        <p
          className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950"
          data-testid="correction-in-progress"
        >
          Correction in progress
        </p>
      ) : null}
      {showUnbuiltNotice && unbuiltMessage ? (
        <p
          className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950"
          data-testid="statutory-unbuilt-notice"
        >
          {unbuiltMessage}
        </p>
      ) : null}
      {dashboard?.checks
        .filter(
          (check) =>
            !check.passed &&
            (check.code === "V-CO-008" || check.code === "V-CO-009"),
        )
        .map((check) => (
          <p
            key={check.code}
            className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-950"
            data-testid={
              check.code === "V-CO-008"
                ? "country-incorporation-notice"
                : "country-incorporation-block"
            }
          >
            {check.message}
          </p>
        ))}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-soft">
            Statutory workspace
          </p>
          <h1 className="font-display text-heading-md text-ink">
            {statementsQuery.data?.company_name || "Statutory draft"}
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-ink-secondary">
            {period}. Pack {yearEnd.pack_id} {yearEnd.pack_version}. This page
            stays at this address, so you can leave and come back to the same
            draft.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            data-testid="statutory-view-document"
            aria-pressed={documentView}
            onClick={() => {
              setWorkspaceView("document");
              writeWorkspaceView(meQuery.data?.id, "document");
            }}
            className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink"
          >
            Document
          </button>
          <button
            type="button"
            data-testid="statutory-view-classic"
            aria-pressed={!documentView}
            onClick={() => {
              setWorkspaceView("classic");
              writeWorkspaceView(meQuery.data?.id, "classic");
            }}
            className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink"
          >
            Classic layout
          </button>
          {yearEnd.adopted_trial_balance_id ? (
            <Link
              href={`/dashboard/${yearEnd.adopted_trial_balance_id}/statements?tab=Statutory`}
              className="text-sm font-medium text-accent underline-offset-2 hover:underline"
            >
              Back to statements
            </Link>
          ) : null}
        </div>
      </div>
      </div>

      {documentView ? (
        <ReviewRunPanel
          yearEndId={yearEndId}
          getToken={getToken}
          lastRun={reviewRunQuery.data?.last_run ?? null}
          onRan={() => {
            void reviewRunQuery.refetch();
          }}
        />
      ) : null}
      {error ? (
        <p
          className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800"
          data-testid="statutory-draft-error"
        >
          {error}
        </p>
      ) : null}
      {busy ? <p className="text-sm text-soft">{busy}</p> : null}
      {draftQuery.error ? (
        <p className="text-sm text-red-800">{messageFrom(draftQuery.error)}</p>
      ) : null}
      {dashboardQuery.error ? (
        <StatutoryLoadError
          testId="statutory-dashboard-error"
          message={messageFrom(dashboardQuery.error)}
          onReview={() => selectSection("sub-lines")}
        />
      ) : null}
      {statementsQuery.error ? (
        <StatutoryLoadError
          testId="statutory-statements-error"
          message={messageFrom(statementsQuery.error)}
          onReview={() => selectSection("sub-lines")}
        />
      ) : null}

      {draft?.mapping_notice ? (
        <section
          className="space-y-2 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950"
          data-testid="statutory-mapping-notice"
        >
          <p>{draft.mapping_notice}</p>
          <button
            type="button"
            disabled={busy !== null || !dashboard}
            onClick={() => void acknowledgeMappings()}
            className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:opacity-50"
            data-testid="statutory-acknowledge-mappings"
          >
            Acknowledge
          </button>
        </section>
      ) : null}

      {draft === null && draftQuery.isSuccess ? (
        <section
          className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950"
          data-testid="statutory-draft-missing"
        >
          <p className="font-medium">No working draft is stored for this year end yet.</p>
          <p className="mt-1">
            Adjustments, disclosure answers, and locking belong to a statutory
            trial-balance version. Continuing from a Product 1 trial balance
            keeps that trial balance and does not create one. The adopted pack
            below reloads whenever you open this page.
          </p>
        </section>
      ) : null}

      {priorYearBlocked ? (
        <div
          className="space-y-2 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950"
          data-testid="statutory-first-period-gate"
        >
          <p>Prior-year comparatives are still required before this draft can show figures.</p>
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void markFirstPeriod()}
            className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:opacity-50"
          >
            This is the first financial period
          </button>
        </div>
      ) : null}

      {sectionId === "sections-setup" ? (
        <SectionsSetup
          title={activeMeta?.label ?? ""}
          sections={sections}
          onToggle={(id, enabled) => void toggleSection(id, enabled)}
          pageStarts={setupQuery.data?.page_starts ?? null}
          onPageStart={(id, starts) => void togglePageStart(id, starts)}
          togglesEnabled={canEditDetails && setupQuery.isSuccess && busy === null}
          canReset={canEditDetails && setupQuery.isSuccess}
          onReset={() => void resetReportSetup("sections")}
        />
      ) : null}

      {sectionId === "draft-pdf" ? (
        <section className="space-y-3" data-testid="statutory-outputs">
          <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-soft">
            PDF
          </h2>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              data-testid="statutory-download"
              disabled={
                busy !== null ||
                pdfReason !== null ||
                statementsQuery.data?.renderable !== true
              }
              onClick={() => void downloadPdf()}
              className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:cursor-not-allowed disabled:opacity-50"
            >
              {pdfDownloadLabel(dashboard?.status)}
            </button>
            {pdfReason !== null ? (
              <p className="text-sm text-ink-secondary" data-testid="statutory-download-reason">
                {pdfReason}
              </p>
            ) : null}
          </div>
        </section>
      ) : null}

      {sectionId === "draft-word" ? (
        <section className="space-y-3" data-testid="statutory-word-row">
          <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-soft">
            Word
          </h2>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              data-testid="statutory-download-word"
              disabled={
                busy !== null ||
                wordPreparing ||
                pdfReason !== null ||
                statementsQuery.data?.renderable !== true ||
                draft?.draft_id == null
              }
              onClick={() => void downloadWord()}
              className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:cursor-not-allowed disabled:opacity-50"
            >
              {wordDownloadLabel(dashboard?.status)}
            </button>
            {wordPreparing ? (
              <p className="text-sm text-ink-secondary" data-testid="statutory-word-progress">
                {WORD_PROGRESS_LABEL}
              </p>
            ) : null}
            {wordError ? (
              <p className="text-sm text-red-800" data-testid="statutory-word-error">
                {wordError}
              </p>
            ) : null}
          </div>
        </section>
      ) : null}

      {documentView && isDocumentSection(sectionId) ? (
        <section className="space-y-4" data-testid="statutory-document-face">
          {previewFrame}
          <NarrativeEditor
            yearEndId={yearEndId}
            sectionId={sectionId}
            noteId={noteId}
            canEdit={documentWritable}
          />
          <p
            className="text-sm text-ink-secondary"
            data-testid="statutory-section-changed"
          >
            {(() => {
              const change = sectionChangesQuery.data?.sections.find(
                (row) => row.section_id === sectionId,
              );
              if (change == null) {
                return "No recorded change for this section yet.";
              }
              const when = new Date(change.changed_at).toLocaleString("en-IE");
              return `Last changed by ${change.changed_by ?? "a former user"} on ${when}.`;
            })()}
          </p>
          <section
            className="space-y-3 rounded-md border border-line p-4"
            data-testid="statutory-edit-details"
          >
            <h2 className="text-sm font-semibold text-ink">Edit details</h2>
            {STATEMENT_SECTIONS.has(sectionId) ? (
              <p className="text-sm text-ink-secondary">
                Statement amounts stay read-only. Figures come from the trial balance.
              </p>
            ) : null}
            {sectionId === "directors-responsibilities" ? (
              <DirectorsResponsibilitiesPanel />
            ) : null}
            {(sectionId === "cover" ||
              sectionId === "contents" ||
              sectionId === "directors-info") &&
            detailsQuery.data ? (
              <CompanyDetailsForm
                key={JSON.stringify(detailsQuery.data)}
                yearEndId={yearEndId}
                details={detailsQuery.data}
                canEdit={documentWritable}
                canRecordLegalForm={canRecordClaim && documentWritable}
                busy={busy !== null}
                companyError={companyError}
                companySaved={companySaved}
                onSaveCompany={(next) => void saveCompany(next)}
              />
            ) : null}
            {sectionId === "directors-report" && detailsQuery.data ? (
              reportPart === "principal-activity" ? (
                <PrincipalActivityPanel
                  activity={detailsQuery.data.principal_activity}
                  yearEndId={yearEndId}
                />
              ) : (
                <DirectorsReportForm
                  key={`${reportPart}-${JSON.stringify(detailsQuery.data)}`}
                  part={reportPart}
                  details={detailsQuery.data}
                  canEdit={documentWritable}
                  busy={busy !== null}
                  error={reportError}
                  saved={reportSaved}
                  onSave={(next) => void saveReport(next)}
                />
              )
            ) : null}
            {sectionId === "compilation" && detailsQuery.data ? (
              <CompilationDetailsForm
                key={JSON.stringify(detailsQuery.data)}
                compilationDate={detailsQuery.data.compilation_date}
                compilationSignatory={detailsQuery.data.compilation_signatory}
                canEdit={documentWritable}
                busy={busy !== null}
                error={compilationError}
                saved={compilationSaved}
                onSave={(next) => void saveCompilation(next)}
              />
            ) : null}
            {sectionId === "approval" && detailsQuery.data ? (
              <ApprovalDetailsForm
                key={JSON.stringify(detailsQuery.data)}
                details={detailsQuery.data}
                canEdit={documentWritable}
                busy={busy !== null}
                approvalError={approvalError}
                approvalSaved={approvalSaved}
                onSaveApproval={(next) => void saveApproval(next)}
              />
            ) : null}
            {sectionId === "notes" && detailsQuery.data ? (
              <ParticularsForm
                key={JSON.stringify(detailsQuery.data)}
                details={detailsQuery.data}
                canEdit={documentWritable}
                busy={busy !== null}
                activeAnchor={noteId}
                error={particularsError}
                saved={particularsSaved}
                onSave={(next) => void saveParticulars(next)}
              />
            ) : null}
            {sectionId === "notes" && notesQuery.data ? (
              <NotesLibrary
                rows={notesQuery.data.rows}
                splits={notesQuery.data.splits ?? []}
                setOff={notesQuery.data.set_off ?? ""}
                canEdit={documentWritable}
                busy={busy !== null}
                onAction={changeNoteBlock}
              />
            ) : null}
            {sectionId === "notes" && dashboard?.disclosure_questions ? (
              <DisclosureGroups
                yearEndId={yearEndId}
                questions={dashboard.disclosure_questions}
                canAnswer={documentWritable}
                busy={busy !== null}
                onAnswer={answerDisclosure}
                onMarkRemaining={markRemainingNo}
              />
            ) : null}
          </section>
        </section>
      ) : null}

      {!documentView && sectionId === "notes" && detailsQuery.data ? (
        <ParticularsForm
          key={JSON.stringify(detailsQuery.data)}
          details={detailsQuery.data}
          canEdit={canEditDetails}
          busy={busy !== null || !writable}
          activeAnchor={noteId}
          error={particularsError}
          saved={particularsSaved}
          onSave={(next) => void saveParticulars(next)}
        />
      ) : null}

      {!documentView && sectionId === "notes" && notesQuery.data ? (
        <NotesLibrary
          rows={notesQuery.data.rows}
          splits={notesQuery.data.splits ?? []}
          setOff={notesQuery.data.set_off ?? ""}
          canEdit={Boolean(canEditDetails && writable)}
          busy={busy !== null}
          onAction={changeNoteBlock}
        />
      ) : null}

      {!documentView && activeMeta?.lock != null && sectionId !== "income" && sectionId !== "sofp" ? (
        <section className="space-y-2" data-testid="statutory-section-panel">
          <h2 className="text-sm font-semibold text-ink">{activeMeta.label}</h2>
          {activeMeta.enabled === false ? (
            <div className="space-y-2" data-testid="statutory-section-off">
              <p className="text-sm text-ink-secondary">
                This section is off and will not appear in the PDF. Its data is kept.
              </p>
              {canEditDetails ? (
                <button
                  type="button"
                  data-testid="statutory-turn-on"
                  disabled={!setupQuery.isSuccess || busy !== null}
                  onClick={() => void toggleSection(sectionId, true)}
                  className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                >
                  Turn on
                </button>
              ) : null}
            </div>
          ) : activeMeta.built === false ? (
            <p className="text-sm text-ink-secondary">
              [NOT BUILT: this pack does not build this statement]
            </p>
          ) : sectionId === "directors-report" || sectionId === "compilation" ? (
            <div className="grid gap-6 lg:grid-cols-2">
              <div>
                {sectionId === "directors-report" && detailsQuery.isLoading ? (
                  <p className="text-sm text-soft">Loading the directors&apos; report…</p>
                ) : null}
                {sectionId === "directors-report" && detailsQuery.data ? (
                  reportPart === "principal-activity" ? (
                    <PrincipalActivityPanel
                      activity={detailsQuery.data.principal_activity}
                      yearEndId={yearEndId}
                    />
                  ) : (
                    <DirectorsReportForm
                      key={`${reportPart}-${JSON.stringify(detailsQuery.data)}`}
                      part={reportPart}
                      details={detailsQuery.data}
                      canEdit={canEditDetails}
                      busy={busy !== null}
                      error={reportError}
                      saved={reportSaved}
                      onSave={(next) => void saveReport(next)}
                    />
                  )
                ) : null}
                {sectionId === "compilation" && showCompilationForm(noteId) && detailsQuery.data ? (
                  <CompilationDetailsForm
                    key={JSON.stringify(detailsQuery.data)}
                    compilationDate={detailsQuery.data.compilation_date}
                    compilationSignatory={detailsQuery.data.compilation_signatory}
                    canEdit={canEditDetails}
                    busy={busy !== null}
                    error={compilationError}
                    saved={compilationSaved}
                    onSave={(next) => void saveCompilation(next)}
                  />
                ) : null}
              </div>
              {previewFrame}
            </div>
          ) : (
            <>
              {sectionId === "directors-responsibilities" ? (
                <DirectorsResponsibilitiesPanel />
              ) : null}
              {previewFrame}
            </>
          )}
        </section>
      ) : null}

      {sectionId === "report-setup" && setupQuery.data ? (
        <ReportSetupForm
          key={`${setupQuery.data.rounding}-${setupQuery.data.statement_type}-${setupQuery.data.face_dates.current_end}-${setupQuery.data.column_headers.ended_current}-${setupQuery.data.column_headers.as_at_current}`}
          frameworks={frameworksQuery.data?.frameworks ?? []}
          setup={setupQuery.data}
          busy={busy !== null}
          canReset={canEditDetails}
          onSave={(next) => void saveReportSetup(next)}
          onReset={() => void resetReportSetup("display")}
        />
      ) : null}

      {sectionId === "sub-lines" && yearEnd.adopted_trial_balance_id ? (
        <StatutorySublineReview
          yearEndId={yearEndId}
          onConfirmed={refreshDraft}
        />
      ) : null}

      {sectionId === "trial-balance" && trialBalanceQuery.isLoading ? (
        <p className="text-sm text-soft">Loading the trial balance…</p>
      ) : null}

      {sectionId === "trial-balance" && trialBalanceQuery.error ? (
        <StatutoryLoadError
          testId="statutory-trial-balance-error"
          message={saveMessage(
            trialBalanceQuery.error,
            "The trial balance could not be loaded.",
          )}
          onReview={() => undefined}
        />
      ) : null}

      {sectionId === "trial-balance" && trialBalanceQuery.data ? (
        <div className="space-y-6">
          <TrialBalancePanel
            page={trialBalanceQuery.data}
            canSetPeriodStart={
              canEditDetails &&
              trialBalanceQuery.data.switch_refusal !==
                "This statutory draft is final, locked, or frozen. The period cannot be changed."
            }
            getToken={getToken}
            onRecorded={() => {
              void queryClient.invalidateQueries({
                queryKey: ["trial-balance-page", yearEndId],
              });
              void queryClient.invalidateQueries({
                queryKey: ["draft-dashboard", yearEndId],
              });
              void queryClient.invalidateQueries({
                queryKey: ["statutory-pack"],
              });
              void queryClient.invalidateQueries({
                queryKey: ["statutory-preview", yearEndId],
              });
              void queryClient.invalidateQueries({
                queryKey: ["section-changes", yearEndId],
              });
            }}
          />
          <TrialBalanceSwitch
            yearEndId={yearEndId}
            page={trialBalanceQuery.data}
            canPrepare={canEditDetails}
            rowVersion={draft?.row_version ?? null}
            getToken={getToken}
          />
        </div>
      ) : null}

      {draft?.status === "final" && sectionId !== "drafts" ? (
        <StartNextYear yearEndId={yearEndId} canStart={canEditDetails} />
      ) : null}

      {sectionId === "drafts" ? (
        <DraftList yearEndId={yearEndId} canStartNextYear={canEditDetails} />
      ) : null}

      {sectionId === "prior-year" ? (
        <PriorYearComparatives
          yearEndId={yearEndId}
          canPrepare={
            canEditDetails &&
            draft?.status !== "final" &&
            draft?.status !== "locked" &&
            !draft?.frozen
          }
        />
      ) : null}

      {(sectionId === "company-details" ||
        sectionId === "signatories" ||
        sectionId === "directors-report" ||
        sectionId === "compilation") &&
      detailsQuery.error ? (
        <StatutoryLoadError
          testId="statutory-company-load-error"
          message={saveMessage(
            detailsQuery.error,
            "Company details could not be loaded.",
          )}
          onReview={() => undefined}
        />
      ) : null}

      {!documentView && sectionId === "company-details" && detailsQuery.data ? (
        <CompanyDetailsForm
          key={JSON.stringify(detailsQuery.data)}
          yearEndId={yearEndId}
          details={detailsQuery.data}
          canEdit={canEditDetails}
          canRecordLegalForm={canRecordClaim}
          busy={busy !== null}
          companyError={companyError}
          companySaved={companySaved}
          onSaveCompany={(next) => void saveCompany(next)}
        />
      ) : null}

      {!documentView && sectionId === "signatories" && detailsQuery.data ? (
        <ApprovalDetailsForm
          key={JSON.stringify(detailsQuery.data)}
          details={detailsQuery.data}
          canEdit={canEditDetails}
          busy={busy !== null}
          approvalError={approvalError}
          approvalSaved={approvalSaved}
          onSaveApproval={(next) => void saveApproval(next)}
        />
      ) : null}

      {sectionId === "review" && dashboard ? (
        <section
          className="rounded-md border border-line px-4 py-3"
          data-testid="statutory-review-dashboard"
        >
          <p className="text-xs font-semibold uppercase tracking-[0.12em]">
            Review dashboard
          </p>
          {dashboard.adjustments_notice ? (
            <p className="mt-2 text-sm text-ink" data-testid="statutory-adjustments-notice">
              {dashboard.adjustments_notice}
            </p>
          ) : null}
          <ReadinessSummary
            yearEndId={yearEndId}
            sections={readinessSections}
            readOnly={dashboard.status === "final"}
            documentView={documentView}
          />
          <p className="mt-2" data-testid="statutory-status">
            <span
              className="inline-flex rounded-full border border-line bg-surface-elevated px-3 py-1 text-sm font-semibold text-ink"
              data-testid="statutory-status-pill"
            >
              {statusPillLabel(statusViewFor(dashboard))}
            </span>
          </p>
          {statementsQuery.data ? (
            <KeyFiguresCard
              currency={companyCurrencyQuery.data?.functional_currency ?? null}
              netAssets={statementsQuery.data.net_assets}
              profit={statementsQuery.data.profit}
              turnover={statementsQuery.data.engine_turnover ?? null}
              balanceSheetTotal={statementsQuery.data.engine_balance_sheet_total ?? null}
            />
          ) : null}
          {dashboard.checks.some(
            (check) => check.code === "V-SEC-006" || check.code === "V-SEC-007",
          ) ? (
            <p className="mt-2 text-sm" data-testid="statutory-setup-notices">
              {dashboard.checks
                .filter(
                  (check) => check.code === "V-SEC-006" || check.code === "V-SEC-007",
                )
                .map((check) => check.message)
                .join(" ")}
            </p>
          ) : null}
          <ReviewChecks
            yearEndId={yearEndId}
            checks={dashboard.checks.filter((check) => check.code !== "V-SEC-005")}
            unansweredCount={
              dashboard.unanswered_count ?? dashboard.unanswered_disclosures.length
            }
            renderExtra={(check) =>
              check.code === "V-CO-007" &&
              canEditDetails &&
              currencyCodeFromNotice(check.message) ? (
                <span className="mt-2 block">
                  <span>
                    Confirm the company reports in{" "}
                    <code>{currencyCodeFromNotice(check.message)}</code>.
                  </span>{" "}
                  <button
                    type="button"
                    data-testid="statutory-confirm-currency"
                    disabled={busy !== null}
                    className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                    onClick={() => void confirmCurrency()}
                  >
                    Confirm currency
                  </button>
                </span>
              ) : null
            }
          />
          {yearEnd ? (
            <>
              <CarriedForwardPanel
                yearEndId={yearEndId}
                canConfirm={Boolean(canEditDetails && writable)}
              />
              <SizeInputs
                firstPeriod={yearEnd.first_financial_period}
                currency={companyCurrencyQuery.data?.functional_currency ?? null}
                inputs={yearEnd}
                message={yearEnd.size_message}
                canEdit={canEditDetails}
                lockLabel={auditLockLabel(draft)}
                busy={busy !== null}
                error={sizeError}
                suggestion={{
                  turnover: statementsQuery.data?.engine_turnover ?? null,
                  balanceSheet: statementsQuery.data?.engine_balance_sheet_total ?? null,
                  employees: detailsQuery.data?.average_employees ?? null,
                }}
                onRecord={(body) => void recordSize(body)}
              />
              <AuditExemptionClaim
                claimed={yearEnd.audit_exemption_claimed}
                companyName={statementsQuery.data?.company_name ?? ""}
                approvalDate={detailsQuery.data?.approval_date ?? null}
                signingDirectors={detailsQuery.data?.signing_directors ?? []}
                notExcluded={yearEnd.audit_exemption_not_excluded}
                noMemberNotice={yearEnd.audit_exemption_no_member_notice}
                returnsNotLate={yearEnd.audit_exemption_returns_not_late}
                canRecord={canRecordClaim}
                lockLabel={auditLockLabel(draft)}
                busy={busy !== null}
                positionMessage={
                  dashboard.checks.find((check) => check.code === "V-CO-020")
                    ?.message ?? null
                }
                noticeMessage={
                  dashboard.checks.find(
                    (check) => check.code === "V-CO-021" && !check.passed,
                  )?.message ?? null
                }
                error={claimError}
                conditionsError={conditionsError}
                onRecord={(claimed) => void recordClaim(claimed)}
                onRecordConditions={(body) => void recordConditions(body)}
              />
            </>
          ) : null}
          <FinaliseDraft
            role={meQuery.data?.role}
            status={dashboard.status}
            canFinalise={dashboard.can_finalise}
            blockingCount={
              dashboard.blocking_count ?? blockingFailureCount(dashboard.checks)
            }
            carriedDisclosures={dashboard.carried_disclosures ?? []}
            busy={busy !== null}
            onConfirm={finaliseDraft}
          />
        </section>
      ) : null}

      {sectionId === "disclosures" && dashboard?.disclosure_questions ? (
        <DisclosureGroups
          yearEndId={yearEndId}
          questions={dashboard.disclosure_questions}
          canAnswer={Boolean(canEditDetails && writable)}
          busy={busy !== null}
          onAnswer={answerDisclosure}
          onMarkRemaining={markRemainingNo}
        />
      ) : sectionId === "disclosures" &&
        dashboard &&
        dashboard.unanswered_disclosures.length > 0 ? (
        <section className="space-y-3" data-testid="statutory-disclosures">
          <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-soft">
            Disclosure questions
          </h2>
          <ul className="space-y-2">
            {dashboard.unanswered_disclosures.map((flag) => (
              <li
                key={flag}
                className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line bg-surface-elevated px-4 py-3"
              >
                <span className="text-sm text-ink">{flagLabel(flag)}</span>
                <span className="flex gap-2">
                  <button
                    type="button"
                    disabled={!writable}
                    onClick={() => void answerDisclosure(flag, "yes")}
                    className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                  >
                    Yes
                  </button>
                  <button
                    type="button"
                    disabled={!writable}
                    onClick={() => void answerDisclosure(flag, "no")}
                    className="rounded-md border border-line px-3 py-1.5 text-sm font-semibold text-ink disabled:opacity-50"
                  >
                    No
                  </button>
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {sectionId === "adjustments" && draft?.status === "draft" && dashboard ? (
        <section className="space-y-3" data-testid="statutory-adjustment">
          <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-soft">
            Post an adjustment
          </h2>
          <p className="max-w-3xl text-sm text-ink-secondary">
            A balanced journal on this draft. It does not change the trial
            balance file.
          </p>
          <label className="flex max-w-xl flex-col gap-1.5 text-sm">
            <span className="text-xs font-semibold uppercase tracking-[0.12em] text-soft">
              Narration
            </span>
            <input
              value={narration}
              onChange={(event) => setNarration(event.target.value)}
              className="rounded-md border border-line bg-surface-elevated px-3 py-2 text-sm text-ink"
              data-testid="statutory-adjustment-narration"
            />
          </label>
          <div className="space-y-3">
            {lines.map((line, index) => (
              <div
                key={index}
                className="grid gap-2 rounded-md border border-line bg-surface-elevated p-3 sm:grid-cols-5"
              >
                <input
                  aria-label={`Line ${index + 1} code`}
                  placeholder="Code"
                  value={line.nominal_code}
                  onChange={(event) =>
                    updateLine(index, { nominal_code: event.target.value })
                  }
                  className="rounded-md border border-line px-3 py-2 text-sm"
                />
                <input
                  aria-label={`Line ${index + 1} name`}
                  placeholder="Account name"
                  value={line.account_name}
                  onChange={(event) =>
                    updateLine(index, { account_name: event.target.value })
                  }
                  className="rounded-md border border-line px-3 py-2 text-sm"
                />
                <select
                  aria-label={`Line ${index + 1} statutory line`}
                  value={line.canonical_line}
                  onChange={(event) =>
                    updateLine(index, { canonical_line: event.target.value })
                  }
                  className="rounded-md border border-line px-3 py-2 text-sm"
                >
                  <option value="">Statutory line</option>
                  {(linesQuery.data?.lines ?? []).map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
                <input
                  aria-label={`Line ${index + 1} debit`}
                  placeholder="Debit"
                  value={line.debit}
                  onChange={(event) => updateLine(index, { debit: event.target.value })}
                  className="rounded-md border border-line px-3 py-2 text-sm"
                />
                <input
                  aria-label={`Line ${index + 1} credit`}
                  placeholder="Credit"
                  value={line.credit}
                  onChange={(event) =>
                    updateLine(index, { credit: event.target.value })
                  }
                  className="rounded-md border border-line px-3 py-2 text-sm"
                />
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={!writable || narration.trim().length === 0}
              onClick={() => void postAdjustment()}
              className="rounded-md bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground disabled:opacity-50"
              data-testid="statutory-adjustment-post"
            >
              Post adjustment
            </button>
            <button
              type="button"
              disabled={!writable}
              onClick={() => void lockDraft()}
              className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:opacity-50"
              data-testid="statutory-lock"
            >
              Lock draft
            </button>
          </div>
        </section>
      ) : null}

      {sectionId === "adjustments" && draft?.status === "locked" && draft.tb_version_id !== null && dashboard ? (
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => void newVersion()}
          className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:opacity-50"
          data-testid="statutory-new-version"
        >
          Open the next draft version
        </button>
      ) : null}

      {sectionId === "adjustments" && draft && draft.tb_version_id === null && !draft.frozen && dashboard ? (
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => void startNewReport()}
          className="rounded-md border border-line bg-surface-elevated px-4 py-2 text-sm font-semibold text-ink disabled:opacity-50"
          data-testid="statutory-new-report"
        >
          Start a new statutory report
        </button>
      ) : null}

      {statementsQuery.data ? (
        <section className="space-y-4" data-testid="statutory-draft-pack">
          <p className="text-sm text-ink-secondary">
            Net assets{" "}
            {formatStoredAmount(
              statementsQuery.data.net_assets,
              companyCurrencyQuery.data?.functional_currency ?? null,
            )}
            . Profit{" "}
            {formatStoredAmount(
              statementsQuery.data.profit,
              companyCurrencyQuery.data?.functional_currency ?? null,
            )}
            .
            {statementsQuery.data.renderable ? " Renderable." : " Not renderable."}
          </p>
          {statementsQuery.data.build_error ? (
            <p className="text-sm text-red-800">{statementsQuery.data.build_error}</p>
          ) : null}
          {statementsQuery.data.checks.some((check) => !check.passed) ? (
            <ul className="list-disc space-y-1 pl-5 text-sm text-ink-secondary">
              {statementsQuery.data.checks
                .filter((check) => !check.passed)
                .map((check) => (
                  <li key={check.code}>
                    {severityTag(check)} {check.message}
                  </li>
                ))}
            </ul>
          ) : null}
          {!documentView && (sectionId === "income" || sectionId === "sofp")
            ? previewFrame
            : null}
        </section>
      ) : null}
      </div>
    </div>
  );
}
