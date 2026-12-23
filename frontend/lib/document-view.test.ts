/**
 * Document view is the default, and the sidebar uses the readiness projection.
 * Run: node --experimental-strip-types --test lib/document-view.test.ts
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import {
  DOCUMENT_SECTION_ORDER,
  documentSectionDependsOnFigures,
  documentSectionForFix,
  figureBlockNotice,
  documentSectionState,
  documentSidebarAgrees,
  documentViewKey,
  parseWorkspaceView,
} from "./document-view.ts";
import { firstBlocker, readinessPlainLine } from "./readiness-labels.ts";

const here = dirname(fileURLToPath(import.meta.url));

const readiness = [
  { id: "cover-and-contents", state: "needs input" as const },
  { id: "company", state: "blocker" as const },
  { id: "people", state: "complete" as const },
  { id: "directors-report", state: "needs input" as const },
  { id: "responsibilities-and-approval", state: "complete" as const },
  { id: "statements", state: "complete" as const },
  { id: "policies", state: "complete" as const },
  { id: "notes", state: "needs input" as const },
  { id: "particulars", state: "blocker" as const },
  { id: "practice", state: "needs input" as const },
];

describe("document view preference", () => {
  it("defaults to the document and keys the choice by user", () => {
    assert.equal(parseWorkspaceView(null), "document");
    assert.equal(parseWorkspaceView("classic"), "classic");
    assert.equal(parseWorkspaceView("document"), "document");
    assert.equal(documentViewKey("user-1"), "kastree.document-view.v1:user-1");
  });
});

describe("document sidebar", () => {
  it("lists the printed sections in document order", () => {
    assert.deepEqual([...DOCUMENT_SECTION_ORDER], [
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
    ]);
  });

  it("takes each row state from the readiness projection", () => {
    const rows = DOCUMENT_SECTION_ORDER.map((id) => ({
      id,
      state: documentSectionState(id, readiness),
    }));
    assert.equal(documentSidebarAgrees(rows, readiness), true);
    assert.equal(documentSectionState("cover", readiness), "needs input");
    assert.equal(documentSectionState("directors-info", readiness), "blocker");
    assert.equal(documentSectionState("notes", readiness), "blocker");
    assert.equal(documentSectionState("sofp", readiness), "complete");
    assert.equal(documentSectionState("approval", readiness), "complete");
    assert.equal(documentSectionForFix("company-details"), "directors-info");
    assert.equal(documentSectionForFix("signatories"), "approval");
  });
});

describe("readiness summary", () => {
  it("uses plain English and keeps one next blocker", () => {
    assert.equal(
      readinessPlainLine({
        id: "company",
        label: "Company details",
        state: "blocker",
        blocker_codes: ["V-CO-001", "V-CO-002", "V-CO-007", "V-CO-010"],
      }),
      "Company details: 4 things to fill in",
    );
    assert.equal(
      firstBlocker([
        { id: "company", state: "needs input" },
        { id: "people", state: "blocker" },
      ])?.id,
      "people",
    );
  });

  it("keeps the classic sidebar and locks the document edit face", () => {
    const workspace = readFileSync(
      join(here, "../components/statutory/StatutoryDraftWorkspace.tsx"),
      "utf8",
    );
    assert.equal(workspace.includes("WorkspaceSidebar"), true);
    assert.equal(workspace.includes("statutory-document-sidebar") || workspace.includes("DocumentSidebar"), true);
    assert.equal(workspace.includes("statutory-view-classic"), true);
    assert.equal(workspace.includes("statutory-view-document"), true);
    assert.equal(workspace.includes("statutory-edit-details"), true);
    assert.equal(workspace.includes("canEdit={documentWritable}"), true);
    assert.equal(workspace.includes("Statement amounts stay read-only"), true);
    assert.equal(workspace.includes("blocker_codes.join"), false);
    assert.equal(workspace.includes("statutory-readiness-details"), true);
    assert.equal(workspace.includes("statutory-readiness-next"), true);
    assert.equal(workspace.includes("ReviewRunPanel"), true);
    assert.equal(workspace.includes("documentView ? ("), true);
  });
});

describe("on-request review checks", () => {
  it("keeps the run button in the document view", () => {
    const panel = readFileSync(
      join(here, "../components/statutory/ReviewRunPanel.tsx"),
      "utf8",
    );
    assert.equal(panel.includes("Run review checks"), true);
    assert.equal(panel.includes("Arithmetic"), true);
    assert.equal(panel.includes("Agreement"), true);
    assert.equal(panel.includes("Disclosures"), true);
    assert.equal(panel.includes("statutory-review-last-run"), true);
  });
});

describe("unrenderable document preview", () => {
  it("keeps fact sections and blocks figure sections", () => {
    assert.equal(documentSectionDependsOnFigures("cover"), false);
    assert.equal(documentSectionDependsOnFigures("directors-report"), false);
    assert.equal(documentSectionDependsOnFigures("approval"), false);
    assert.equal(documentSectionDependsOnFigures("income"), true);
    assert.equal(documentSectionDependsOnFigures("sofp"), true);
    assert.equal(documentSectionDependsOnFigures("income-retained"), true);
    assert.equal(documentSectionDependsOnFigures("notes"), true);
    const notice = figureBlockNotice(
      "sofp",
      [
        {
          id: "statements",
          label: "Statements",
          blocker_codes: ["V-RE-001"],
          fix: { section: "income" },
        },
      ],
      [
        {
          code: "V-RE-001",
          passed: false,
          message: "Retained earnings must roll forward.",
        },
      ],
      null,
    );
    assert.deepEqual(notice.reasons, ["Retained earnings must roll forward."]);
    assert.equal(notice.fix.section, "income");
    assert.equal(notice.fixLabel, "Statements");
    const workspace = readFileSync(
      join(here, "../components/statutory/StatutoryDraftWorkspace.tsx"),
      "utf8",
    );
    assert.equal(workspace.includes("statutory-figure-blocked"), true);
    assert.equal(workspace.includes("statutory-figure-fix"), true);
    assert.equal(workspace.includes("FACT_PREVIEW_SECTIONS"), true);
    assert.equal(workspace.includes("NarrativeEditor"), true);
  });
});
