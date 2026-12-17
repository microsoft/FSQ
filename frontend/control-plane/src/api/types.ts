export const PLATFORM_IDS = ['android', 'ios', 'web', 'windows', 'macos'] as const;
export type PlatformId = typeof PLATFORM_IDS[number];
export type QuickTestPlatformId = PlatformId;
export type RunMode = 'explore' | 'strict';
export type TaskStatus =
  | 'preparing'
  | 'running'
  | 'finalizing'
  | 'success'
  | 'failed'
  | 'inconclusive'
  | 'cancelled'
  | 'error';
export type EvidenceTab = 'screen' | 'ui-tree' | 'logs' | 'case-yaml';
export type LoadState = 'idle' | 'loading' | 'ready' | 'error';

export interface ApiErrorBody {
  code: string;
  message: string;
  action: string;
  details?: unknown;
}

export interface PlatformOption { id: PlatformId; label: string }
export interface ActiveTaskSummary {
  requestId: string;
  runId: string | null;
  targetId: string | null;
  application: string | null;
  platform: PlatformId;
  workflow: 'quick-test';
  mode: RunMode;
  status: TaskStatus;
}
export interface BootstrapResponse {
  apiVersion: string;
  platforms: PlatformOption[];
  quickTestPlatforms?: PlatformOption[];
  busy: boolean;
  activeTask: ActiveTaskSummary | null;
}

export type ReadinessStatus = 'ready' | 'unavailable' | 'error';
export type DiagnosticStatus = ReadinessStatus | 'not_applicable' | 'pending';
export interface PrerequisiteRecord { identifier: string; code?: string | null; status: DiagnosticStatus; message: string; action?: string | null; commands: string[] }
export interface DiagnosticDetail { status: DiagnosticStatus; code: string | null; message: string; action: string }
export interface RawDiagnosticDetail { status: DiagnosticStatus; code: string | null; message: string | null; action: string | null }
export interface QuickDiagnostics {
  platformId: QuickTestPlatformId;
  platform: DiagnosticDetail;
  provider: DiagnosticDetail;
  target: DiagnosticDetail;
  strict: DiagnosticDetail;
  prerequisites: (PrerequisiteRecord & { code: string | null; action: string | null })[];
  commands: Record<'caseCreate' | 'caseTest' | 'caseTestSuggest' | 'prepare', DiagnosticDetail>;
  checks: Record<'configuration' | 'runtime' | 'target_configuration' | 'target_availability' | 'strict_core' | 'provider' | 'suggestion_analyzer' | 'dynamic_agent', RawDiagnosticDetail>;
  status: 'ready' | 'partial' | 'unavailable' | 'pending';
  checkedAt: string;
  targetId?: string | null;
}
export interface TimelineEvent {
  sequence: number;
  time?: string | null;
  phase?: string;
  stepId?: string;
  label?: string;
  tool?: string | null;
  status?: string;
  durationMs?: number | null;
  message?: string;
  level?: string;
  payload?: unknown;
  toolCallId?: string;
  toolArguments?: unknown;
  toolOutputPreview?: unknown;
}
export interface StrictCaseStep {
  aggregateStatus?: string;
  evidenceErrors?: Record<string, unknown>[];
  stepId: string;
  sourceStepId?: string;
  stepExecutionId?: string | null;
  invocationPath?: string[];
  skipReason?: string | null;
  blockedByStep?: string | null;
  attemptIndex?: number;
  maxAttempts?: number;
  attempts?: Record<string, unknown>[];
  index: number;
  authoredActionName: string;
  actionName: string;
  kind: string;
  status?: string;
  durationMs?: number | null;
  failureCategory?: string | null;
  message?: string | null;
}
export type RunSnapshot = ActiveTaskSummary & {
  error?: ApiErrorBody | null;
  suggestedCaseName?: string | null;
  recordingDraft?: boolean | null;
  source: {
    goal?: string;
    app?: string;
    sandbox?: 'wsb';
    casePath?: string;
    caseName?: string;
    caseYaml?: string;
    caseContent?: string;
    caseSteps?: StrictCaseStep[];
    baselineRunId?: string;
    baselineDurationMs?: number;
  };
  startedAt: string;
  completedAt: string | null;
  cancelRequested: boolean;
  events: TimelineEvent[];
  activeStep: { stepId: string; label?: string } | null;
  result: Record<string, unknown> | null;
  summary: string;
  screenshotRevision: number;
  uiSnapshotRevision: number;
  evidenceAvailable: boolean;
  reportAvailable: boolean;
  terminal: boolean;
}
export interface StartRunResponse { requestId: string }
export type QuickTestPayload =
  | { platform: 'android' | 'ios' | 'web'; targetId: string; goal: string; app?: string }
  | { platform: 'windows'; goal: string; app?: string; sandbox?: 'wsb' }
  | { platform: 'macos'; goal: string; app?: string };
export interface QuickTestNameSuggestionResponse {
  suggested: boolean;
  module: string;
  slug: string;
  path: string;
  title?: string | null;
  reason?: string;
}
export interface QuickTestSaveCasePayload {
  runId?: string;
  requestId?: string;
  module: string;
  slug: string;
  updateProjectConfig?: boolean;
}
export interface QuickTestSaveCaseResponse {
  status: 'created' | 'unchanged';
  path: string;
  module: string;
  slug: string;
  platform: QuickTestPlatformId;
  projectConfigUpdated: boolean;
  message: string;
}
export interface QuickTestProjectCase {
  path: string;
  platform: QuickTestPlatformId | null;
  module: string;
  slug: string;
  name: string;
  description: string | null;
  appId: string | null;
  commandCount: number;
  requiresAiAssertion: boolean;
  validationStatus: 'validated' | 'invalid';
  selectable: boolean;
  diagnostics: string[];
  yamlPreview: string | null;
}
export interface QuickTestProjectCaseGroup {
  platform: string;
  module: string;
  cases: QuickTestProjectCase[];
}
export interface QuickTestCasesResponse {
  root: string;
  cases: QuickTestProjectCase[];
  groups: QuickTestProjectCaseGroup[];
  truncated: boolean;
}
export interface QuickTestReplayPayload {
  casePath: string;
  app?: string;
  device?: string;
  sandbox?: 'wsb';
  baselineRunId?: string;
  baselineDurationMs?: number;
}
export interface QuickTestReplayBatchPayload {
  casePaths: string[];
  app?: string;
  device?: string;
  sandbox?: 'wsb';
  failFast?: boolean;
}
export interface QuickTestReplayBatchCaseResult {
  casePath: string;
  caseName: string;
  caseId: string;
  platform: QuickTestPlatformId;
  status: 'pending' | 'running' | 'success' | 'failed' | 'inconclusive' | 'cancelled' | 'error' | 'skipped';
  runId: string | null;
  reportPath: string | null;
  durationMs: number | null;
  diagnosisSummary: string | null;
  errorMessage: string | null;
  warnings: string[];
}
export interface QuickTestReplayBatchSnapshot {
  batchId: string;
  platform: QuickTestPlatformId;
  status: 'running' | 'success' | 'failed' | 'inconclusive' | 'cancelled' | 'error';
  terminal: boolean;
  cancelRequested: boolean;
  failFast: boolean;
  sandbox: 'wsb' | null;
  total: number;
  completed: number;
  passed: number;
  failed: number;
  inconclusive: number;
  error: number;
  skipped: number;
  durationMs: number | null;
  startedAt: string;
  completedAt: string | null;
  currentCasePath: string | null;
  currentIndex: number | null;
  suiteId: string | null;
  suiteResultPath: string | null;
  summary: string;
  cases: QuickTestReplayBatchCaseResult[];
  warnings: string[];
  errorDetail?: ApiErrorBody | null;
}
export interface QuickTestChoice {
  id: string;
  label: string;
  selectable: boolean;
  status: ReadinessStatus;
  kind?: 'simulator' | 'device' | null;
  state?: 'booted' | 'shutdown' | 'connected' | 'unavailable' | 'unknown' | null;
}
export interface QuickTestContext {
  platform: QuickTestPlatformId;
  targetId: string | null;
  canStart: boolean;
  choices: QuickTestChoice[];
  checks: { id: string; status: DiagnosticStatus; message: string; action: string }[];
  diagnostics: QuickDiagnostics | null;
}
export interface UiSnapshotResponse {
  revision: number;
  timestamp: string | null;
  stepId: string | null;
  mimeType: string;
  format: string;
  content: string;
}
export interface StepArtifact {
  redacted?: boolean;
  transformed?: boolean;
  displayTransformed?: boolean;
  coverage?: ReportFact;
  compaction?: ReportFact;
  captureOccurrence?: number | null;
  stepExecutionId?: string | null;
  availability?: string;
  unavailableReason?: string | null;
  normalizedContent?: string;
  artifactId?: string;
  captureReason?: string;
  attemptIndex?: number;
  truncated?: boolean;
  kind: 'screenshot' | 'ui_snapshot';
  phase: string;
  timestamp: string | null;
  mimeType: string;
  format?: string;
  contentBase64?: string;
  content?: string;
  error?: string;
  sizeBytes?: number;
}
export interface StepArtifactsResponse {
  comparison?: ReportFact | null;
  available: boolean;
  stepId: string;
  artifacts: StepArtifact[];
  message: string | null;
}
export interface ReplayFrame {
  index: number;
  timestamp: number | null;
  mimeType: string;
  contentBase64?: string;
  error?: string;
  sizeBytes?: number;
}
export interface ReplayFramesResponse { available: boolean; frames: ReplayFrame[]; message: string | null }
export interface ReplayVideoResponse {
  available: boolean;
  videoUrl: string | null;
  mimeType?: string;
  sizeBytes?: number;
}
export type ProviderAuthMode = 'api_key' | 'credential' | 'device_flow' | 'gh_cli';
export interface OpenAIConfigPayload { modelName: string; apiKey: string }
export interface OpenAIProviderConfig extends OpenAIConfigPayload { type: 'openai'; authMode: 'api_key' }
export interface OpenAIModelsResponse { models: { id: string; name: string }[] }
export interface DeepSeekConfigPayload { modelName: string; apiKey: string }
export interface DeepSeekProviderConfig extends DeepSeekConfigPayload { type: 'deepseek'; authMode: 'api_key' }
export interface GoogleGeminiConfigPayload { modelName: string; apiKey: string }
export interface GoogleGeminiProviderConfig extends GoogleGeminiConfigPayload { type: 'google_gemini'; authMode: 'api_key' }
export type KimiRegion = 'cn' | 'global';
export interface KimiModelsPayload { region: KimiRegion; apiKey: string }
export interface KimiConfigPayload extends KimiModelsPayload { modelName: string }
export interface KimiProviderConfig extends KimiConfigPayload { type: 'kimi'; authMode: 'api_key' }
export interface AzureProviderConfig {
  type: 'azure_openai';
  authMode: 'api_key' | 'credential';
  modelName: string;
  baseUrl: string;
  apiKey: string;
}
export interface GitHubProviderConfig {
  type: 'github_copilot';
  authMode: 'device_flow' | 'gh_cli';
  modelName: string;
}
export type ProviderConfig = OpenAIProviderConfig | AzureProviderConfig | DeepSeekProviderConfig | GoogleGeminiProviderConfig | KimiProviderConfig | GitHubProviderConfig;
export type ConfigResponse =
  | { configured: false; provider: null }
  | { configured: true; provider: ProviderConfig };
export interface AzureConfigPayload { baseUrl: string; modelName: string; apiKey: string }
export interface GitHubCopilotModel { id: string; name: string }
export interface GitHubModelsResponse {
  modelName: string;
  models: GitHubCopilotModel[];
}
export type GitHubDeviceFlowResponse =
  | { authRequestId: string; status: 'waiting'; verificationUri: string; userCode: string; expiresAt: string; pollIntervalSeconds: number; message?: string }
  | { authRequestId: string; status: 'loading_models'; expiresAt: string; pollIntervalSeconds: number; message?: string }
  | { authRequestId: string; status: 'ready'; expiresAt: string; models: GitHubCopilotModel[]; message?: string }
  | { authRequestId: string; status: 'model_error'; expiresAt: string; message: string }
  | { authRequestId: string; status: 'success' | 'failed' | 'expired' | 'cancelled'; message?: string };
export interface ConnectionTestResponse {
  success: true;
  provider: 'openai' | 'azure_openai' | 'deepseek' | 'google_gemini' | 'kimi' | 'github_copilot';
  modelName: string;
  durationMs: number;
}

export interface RequestResource<T> {
  state: LoadState;
  data: T | null;
  error: ApiErrorBody | null;
}
export type ReportFact = Record<string, unknown>;
export interface PublicRunReport {
  schema_version: 'fsq.report/v1';
  run: ReportFact; source: ReportFact; execution: ReportFact; verification: ReportFact; evidence: ReportFact; processing: ReportFact;
  steps: ReportFact[]; tool_calls: ReportFact[]; logs: ReportFact[]; artifacts: ReportFact[];
  metrics: ReportFact; lineage: ReportFact; comparison: ReportFact; warnings: unknown[];
}
export interface RunReportResponse { run_id: string; platform: PlatformId; report: PublicRunReport; warnings: unknown[] }
export interface HistoryRun { result?: ReportFact | null; evidence?: ReportFact | null; liveness?: string | null; persisted_status?: string | null; run_id: string; platform: PlatformId; mode?: string | null; status: string | null; started_at?: string | null; duration_ms?: number | null; source?: ReportFact | null; warnings: unknown[] }
export interface HistoryResponse { platforms: PlatformId[]; filters: ReportFact; matched_count: number; returned_count: number; truncated: boolean; runs: HistoryRun[]; warnings: unknown[] }
export type ReportFormat = 'json' | 'junit' | 'html' | 'bundle';
export interface ReportExportResponse { run_id: string; platform: PlatformId; export_id: string; format: ReportFormat; files: { file_id: string; name: string; mime_type: string; size_bytes: number; sha256?: string; download_url: string }[]; warnings: unknown[] }
