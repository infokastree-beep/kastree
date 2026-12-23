/** Shared TypeScript types for the core upload → mapping → dashboard loop. */

export interface IOrganisation {
  id: string;
  name: string;
  subscription_tier: string;
  subscription_status: string;
  functional_currency: string;
  jurisdiction: string | null;
  letterhead_address: string | null;
  letterhead_contact: string | null;
  created_at: string;
}

export interface IClient {
  id: string;
  org_id: string;
  name: string;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ClientCreateRequest {
  name: string;
}

export interface ClientListResponse {
  items: IClient[];
  total: number;
  limit: number;
  offset: number;
}

export interface RecentItem {
  entity_type: string;
  entity_id: string;
  action: string;
  changed_at: string;
  label: string;
  client_id: string | null;
  year_end_id: string | null;
}

export interface RecentsResponse {
  note: string;
  items: RecentItem[];
}

export interface ICompany {
  id: string;
  client_id: string;
  name: string;
  company_number: string | null;
  country_of_incorporation: string | null;
  legal_form: string | null;
  industry: string | null;
  company_type: "trading" | "holding";
  functional_currency: string;
  materiality_threshold_pct: string;
  materiality_threshold_abs: string;
  materiality_suggestion_dismissed_at: string | null;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CompanyCreateRequest {
  name: string;
  company_number?: string | null;
  country_of_incorporation?: string | null;
  legal_form?: string | null;
  industry?: string | null;
  company_type?: "trading" | "holding";
  functional_currency?: string;
}

export interface CompanyUpdateRequest {
  name?: string;
  company_number?: string | null;
  country_of_incorporation?: string | null;
  legal_form?: string | null;
  industry?: string | null;
  company_type?: "trading" | "holding";
  functional_currency?: string;
  acknowledge_currency_change?: boolean;
  materiality_threshold_pct?: string;
  materiality_threshold_abs?: string;
}

export interface CompanyListResponse {
  client_id: string;
  items: ICompany[];
  total: number;
}

export interface TrialBalanceListItem {
  id: string;
  company_id: string;
  period_end: string;
  status: string;
  created_at: string;
}

export interface TrialBalanceResponse {
  id: string;
  company_id: string;
  period_end: string;
  period_start: string | null;
  status: string;
  currency: string | null;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface TrialBalanceListResponse {
  items: TrialBalanceListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface UploadAcceptedResponse {
  tb_id: string;
  job_id: string;
  status: "pending";
  message: string;
}

/** Phase 1 PDF-TB extract — review UI before normal upload. */
export interface ExtractedTbRow {
  account_code: string;
  account_name: string;
  debit: string;
  credit: string;
  row_index: number;
}

export interface PdfTbExtractResponse {
  rows: ExtractedTbRow[];
  method: "pdfplumber_table" | "pdfplumber_words" | "ocr_tesseract";
  page_count: number;
  warnings: string[];
  message: string;
}

/** Phase 3 GL → TB convert — review UI before normal upload. */
export interface GlConvertResponse {
  rows: ExtractedTbRow[];
  mode: "A" | "B" | "C";
  period_start: string;
  period_end: string;
  included_count: number;
  excluded_count: number;
  opening_count: number;
  total_debits: string;
  total_credits: string;
  pipeline_eligible: boolean;
  warnings: string[];
  message: string;
}

/** Read-only preview of which prior TB variance auto-detection would pick. */
export interface PriorPeriodPreview {
  company_id: string;
  company_name: string;
  period_end: string;
  prior_tb_id: string | null;
  prior_period_end: string | null;
  prior_status: string | null;
}

export interface StatusResponse {
  tb_id: string;
  status: string;
  progress_pct: number;
  current_step: string | null;
  error_message: string | null;
  jobs: Array<{
    job_type: string;
    status: string;
    started_at: string | null;
    completed_at: string | null;
  }>;
}

export interface MappingItem {
  id: string;
  source_code: string | null;
  source_name: string;
  suggested_canonical_line: string;
  confidence: number | null;
  method: string;
  is_confirmed: boolean;
  is_ignored: boolean;
}

export interface MappingResponse {
  tb_id: string;
  mapping_rate: number;
  unmapped_count: number;
  mappings: MappingItem[];
}

export interface MappingConfirmItem {
  id: string;
  canonical_line: string;
  is_confirmed: boolean;
  is_ignored: boolean;
}

export interface MappingConfirmResponse {
  tb_id: string;
  confirmed_count: number;
  validation_job_id: string;
  status: string;
}

export interface ValidationCheck {
  check_name: string;
  passed: boolean;
  severity: "error" | "warning" | "info";
  message: string;
  details?: Record<string, string> | null;
}

export interface ValidationResponse {
  tb_id: string;
  all_passed: boolean;
  can_generate_statements: boolean;
  checks: ValidationCheck[];
}

export interface StatementLine {
  id: string;
  line_item_code: string;
  line_item_name: string;
  /** Current-period face amount; null when the line exists only on the prior side. */
  amount: string | null;
  /** Prior-period face amount; null when missing on prior (em dash) or no prior TB. */
  prior_amount?: string | null;
  is_subtotal: boolean;
  display_order: number;
  source_account_ids: string[];
}

export interface StatementBlock {
  statement_type: "SOPL" | "SOFP" | "SOCIE";
  generated_at: string;
  lines: StatementLine[];
}

export interface StatementsResponse {
  tb_id: string;
  company_id: string;
  period_end: string;
  prior_tb_id?: string | null;
  prior_period_end?: string | null;
  functional_currency: string;
  statements: StatementBlock[];
  /** True when company mappings were updated after these statements were generated. */
  mappings_stale?: boolean;
}

/** Evidence-graph drill-down for one statement face line. */
export interface StatementLineSourceAccount {
  mapping_id: string;
  account_code: string;
  account_name: string;
  canonical_line: string;
  net_balance: string;
  face_amount: string;
}

export interface StatementLineSourcesResponse {
  tb_id: string;
  statement_type: "SOPL" | "SOFP" | "SOCIE";
  line_id: string;
  line_item_code: string;
  line_item_name: string;
  is_subtotal: boolean;
  amount: string;
  functional_currency: string;
  sources: StatementLineSourceAccount[];
  sources_face_total: string;
}

export type VarianceDirection = "increase" | "decrease" | "new" | "removed";

export interface VarianceCommentary {
  text: string;
  reasoning?: string | null;
  confidence?: "high" | "medium" | "low" | null;
  is_ai_generated?: boolean;
  is_edited?: boolean;
  edited_by_user_id?: string | null;
  original_text?: string | null;
}

export interface CommentaryFeedbackRequest {
  variance_id: string;
  line_item_code: string;
  thumbs_up?: boolean | null;
  corrected_text?: string | null;
}

export interface CommentaryFeedbackResponse {
  id: string;
  variance_id: string;
  user_id: string;
  line_item_code: string;
  thumbs_up: boolean | null;
  corrected_text: string | null;
  created_at: string;
  commentary_updated: boolean;
}

export interface VarianceItem {
  line_item_code: string;
  line_item_name: string;
  current_amount: string;
  prior_amount: string;
  variance_amount: string;
  variance_pct: string | null;
  direction: VarianceDirection;
  is_material: boolean;
  commentary?: VarianceCommentary | null;
}

export interface VarianceResponse {
  tb_id: string;
  variance_id?: string | null;
  company_id?: string | null;
  period_end?: string | null;
  prior_tb_id: string | null;
  variance_available: boolean;
  message: string | null;
  materiality_threshold_pct: number | null;
  materiality_threshold_abs: string | null;
  items: VarianceItem[];
}

export type BusinessHealthConfidence = "high" | "medium" | "low";

export interface BusinessHealthResult {
  summary: string;
  key_points: string[];
  confidence: BusinessHealthConfidence;
  is_ai_generated?: boolean;
  is_edited?: boolean;
  reasoning?: string | null;
}

export interface BusinessHealthResponse {
  tb_id: string;
  prior_tb_id: string | null;
  available: boolean;
  message: string | null;
  health: BusinessHealthResult | null;
}

export type CompanyType = "trading" | "holding";

export interface PerformancePeriodMetrics {
  revenue: string | null;
  gross_profit: string | null;
  net_profit: string | null;
  cash: string | null;
  cost_of_sales: string | null;
  operating_expenses: string | null;
  depreciation: string | null;
}

export interface PerformancePeriod {
  tb_id: string;
  period_end: string;
  metrics: PerformancePeriodMetrics;
  /** Present on live API; optional for older preview fixtures. */
  bucket_key?: string;
  is_partial?: boolean;
  source_period_count?: number;
}

export interface PerformanceExpenseShare {
  code: "cost_of_sales" | "operating_expenses" | "depreciation";
  label: string;
  amount: string;
}

export type PerformanceGranularity = "monthly" | "quarterly" | "yearly";

export interface PerformanceOverviewResponse {
  tb_id: string;
  company_id: string;
  period_end: string;
  functional_currency: string;
  period_count: number;
  granularity?: PerformanceGranularity;
  periods: PerformancePeriod[];
  expense_breakdown: PerformanceExpenseShare[];
}

export interface MaterialitySuggestionResponse {
  tb_id: string;
  company_id: string;
  available: boolean;
  message: string | null;
  company_type: CompanyType;
  benchmark_basis: "profit_before_tax" | "total_equity" | null;
  benchmark_amount: string | null;
  range_pct_low: string | null;
  range_pct_high: string | null;
  suggested_pct: string | null;
  suggested_abs: string | null;
  current_pct: string;
  current_abs: string;
  dismissed: boolean;
  disclaimer: string;
}

export type RiskSeverity = "warning" | "critical";

export interface RiskAffectedAccount {
  account_code: string;
  account_name: string;
  net_balance: string;
}

export interface RiskFlag {
  id: string;
  rule_name: string;
  severity: RiskSeverity;
  description: string;
  affected_accounts: RiskAffectedAccount[] | null;
  recommended_action: string | null;
}

export interface RiskFlagsResponse {
  tb_id: string;
  flags: RiskFlag[];
  unusual_variance_history_months: number;
}

export type ExportFormat = "xlsx" | "csv" | "pdf";
export type ExportStatus = "pending" | "processing" | "complete" | "failed";

export interface ExportAcceptedResponse {
  export_id: string;
  tb_id: string;
  status: "pending";
  message: string;
}

export interface ExportStatusResponse {
  id: string;
  tb_id: string;
  format: ExportFormat;
  status: ExportStatus;
  file_url: string | null;
  error_message: string | null;
}

export type CopilotCitationSource =
  | "performance"
  | "variance"
  | "expense_mix"
  | "risk"
  | "commentary"
  | "health"
  | "glossary";

export interface CopilotCitation {
  source: CopilotCitationSource;
  line_code: string | null;
  period_end: string | null;
}

export interface CopilotAskResponse {
  company_name: string;
  period_end: string;
  prior_period_end: string | null;
  answer_markdown: string;
  citations: CopilotCitation[];
  confidence: "high" | "medium" | "low" | null;
  refused: boolean;
  refusal_message: string | null;
  dropped_sentence_count: number;
  turn_id: string;
}
