import logoUrl from '../../../docs/assets/logo-light.svg';
import mediaPosterUrl from '../../../docs/media/v0.5.5-android-demo-poster.png';
import executionUrl from '../../../docs/media/v0.5.5-edge-toolbar-persisted-in-wsb.png';
import resultUrl from '../../../docs/media/v0.5.5-run-report-overview.png';
import captionsUrl from '../../../docs/media/v0.5.5-android-strict-replay-demo.en.vtt?url&no-inline';

const repository = 'https://github.com/microsoft/FSQ';
const repositoryFile = repository + '/blob/main';
const publishedVideoUrl = 'https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4';

export type WebsiteMedia = Readonly<{
  poster: string;
  source: string;
  destination: string;
  captions: string;
  captionsDownloadUrl: string;
  alt: string;
  caption: string;
  provenanceLabel: string;
  provenanceUrl: string;
  width: number;
  height: number;
  duration: string;
}>;

export const websiteContent = {
  canonicalUrl: 'https://microsoft.github.io/FSQ/',
  logo: { source: logoUrl, alt: 'FSQ — Fully Self Quality' },
  navigation: {
    label: 'Main navigation', home: 'FSQ website home', workflow: 'How it works',
    benchmarks: 'Benchmarks',
    setup: 'Try FSQ', repository: 'GitHub repository',
  },
  skipLink: 'Skip to content',
  hero: {
    eyebrow: 'Open source · Alpha · Human in control',
    title: 'Describe a goal. Test the real app.',
    description: 'Record once with AI. Replay strictly with zero LLM in CI',
    setupAction: 'Try FSQ locally', mediaAction: 'Watch the demo',
  },
  workflow: {
    title: 'From goal to evidence.',
    introduction: 'One closed loop from end to end: describe a goal and capture a reviewable .fsq.yaml contract, execute it on the real app inside Windows Sandbox, and inspect the Strict offline HTML evidence report.',
    steps: [
      {
        title: 'Describe the goal and capture a .fsq.yaml contract.',
        body: 'Start with a natural-language goal—launch Microsoft Edge in a clean Windows Sandbox, enable both Home and History toolbar switches, restart Edge, and verify both persist—then record it once into a version-controlled .fsq.yaml Case.',
        codeLabel: 'examples/windows/settings-toolbar-persistence.fsq.yaml',
        codeUrl: repositoryFile + '/examples/windows/settings-toolbar-persistence.fsq.yaml',
        code: [
          'schemaVersion: fsq.ai-test/v1',
          'name: settings-toolbar-persistence',
          'platform: windows',
          'appId: edge',
          '---',
          '- launchApp: {}',
          '- typeText: { target: Edge address bar, text: edge://settings/appearance }',
          '- clickOn: { target: Turn on Home, locator: { title: Home, control_type: Button } }',
          '- clickOn: { target: Turn on History, locator: { title: History, control_type: Button } }',
          '- killApp: {}',
          '- launchApp: {}',
          '- assertState: { target: Home switch after restart, checked: true }',
          '- assertState: { target: History switch after restart, checked: true }',
        ].join('\n'),
        caption: 'Reviewable .fsq.yaml contract recorded once and replayed with fsq case test --sandbox wsb.',
      },
      {
        title: 'Run on the real app inside Windows Sandbox.',
        body: 'FSQ drives real desktop, mobile, and web interfaces while capturing actions and screen evidence. Here, Microsoft Edge runs in a clean Windows Sandbox, enables both Home and History toolbar buttons, restarts completely, and verifies that both settings persist.',
        image: executionUrl, width: 2100, height: 1518,
        alt: 'Microsoft Edge running in Windows Sandbox showing Home and History buttons enabled on the toolbar and toggled on in Appearance / Toolbar settings after restart.',
        caption: 'FSQ v0.5.5 real-app execution in Windows Sandbox: Edge toolbar persistence verified after restart.',
      },
      {
        title: 'Inspect the Strict offline evidence report.',
        body: 'The FSQ v0.5.5 Strict evidence report separates execution status, verification status, evidence completeness, and every deterministic step with inspectable artifacts. Replay verified Cases strictly with zero LLM calls in CI.',
        image: resultUrl, width: 2880, height: 1800,
        alt: 'FSQ v0.5.5 Strict evidence report showing PASSED status, complete evidence, run outcomes, and the step timeline for settings-toolbar-persistence.',
        caption: 'FSQ v0.5.5 Strict evidence report (fsq.report/v1) from zero-LLM deterministic replay.',
      },
    ],
  },
  platforms: ['Web', 'Android', 'iOS', 'Windows', 'macOS'],
  platformLine: { label: 'Supported targets:', qualifier: 'subject to', action: 'platform-specific prerequisites' },
  setup: {
    label: 'Get started locally', title: 'Choose how to begin.',
    introduction: 'Two equal ways to run one test. You need Python 3.11+, a supported configured Provider and selected model, and platform-specific prerequisites.',
    firstRun: 'No project registration or platform initialization is needed. Review the result and evidence first; replay is always a separate action.',
    codingAgent: {
      title: 'Coding Agent',
      body: 'Add the FSQ Skill, then ask your Coding Agent to run the goal below with FSQ.',
      warning: 'Never paste Provider credentials into Coding Agent chat.',
      details: 'Skill setup and first run',
      detail: 'Install or upgrade fsq-agent and run fsq init --agent skill in your project. Reload the Coding Agent, choose Web and an available browser, then ask it to verify the goal below with fsq case create without publishing a Case. The Skill reports actual progress and evidence.',
      action: 'Open Coding Agent setup',
    },
    fsqUi: {
      title: 'FSQ UI',
      body: 'Install FSQ and open the local UI. Create / Run opens directly; paste the same goal there.',
      warning: 'Configure your Provider and model in the local FSQ UI.',
      details: 'Install and run your first test',
      detail: 'Run the commands below. Configure a Provider and model in Settings. Return to Create / Run, select Web and a browser, paste the goal, then start. Open the report to inspect the result and evidence.',
      action: 'Open FSQ UI setup',
    },
  },
  setupCommands: ['uv tool install fsq-agent', 'fsq ui'],
  commandPanel: {
    label: 'Terminal', copyAction: 'Copy commands', copiedAction: 'Copied commands',
    accessibleName: 'Commands to install FSQ and open the local UI',
    success: 'Commands copied.', failure: 'Could not copy automatically. Select and copy the commands above.',
  },
  example: {
    title: 'Try a complete user journey.',
    introduction: 'Start with Web in your selected browser. The recorded demonstration uses Android; platform setup and execution differ. Search results and outcomes can vary.',
    goal: 'Use the selected browser to search for the microsoft/FSQ GitHub repository. Open that repository, follow the website link in its About section, and verify that the destination page displays both “Describe a goal.” and “Test the real app.” Report the outcome with the captured page evidence. Only browse public pages. Do not sign in, change repository content, or submit forms. Stop and report a blocker if the repository or About website link cannot be identified.',
    label: 'First test goal', copyAction: 'Copy test goal', copiedAction: 'Copied test goal',
    success: 'Test goal copied.', failure: 'Could not copy automatically. Select and copy the test goal above.',
  },
  capabilities: {
    title: 'Go further when you need to.',
    introduction: 'Start with a goal and inspectable evidence. Choose Case publication and replay when you need them.',
    items: [
      { title: 'Inspect the run.', body: 'Review screenshots, interface state, and events in the report. Keep failures and uncertain outcomes visible alongside successes.' },
      { title: 'Manage reusable Cases.', body: 'Use fsq case create or the browser’s Save Case action to save a validated passing recording. Cases shows project Cases; Runs shows persisted reports.' },
      { title: 'Choose deterministic replay.', body: 'Review the unchanged Case before running fsq case test. Replay is a separate choice with its own prerequisites and repeated effects.' },
    ],
  },
  community: {
    title: 'Help shape FSQ.',
    body: 'If FSQ is useful to you, Star the repository to help others discover it. Tried it? Share what worked, where you got stuck, and what you want to test next.',
    feedback: 'Include the FSQ version, platform, sanitized goal, expected and actual outcome, and only diagnostic excerpts you have reviewed. Remove credentials, personal data, private URLs, paths, and identifiers before sharing.',
  },
  boundary: {
    title: 'Alpha software, local evidence.',
    body: 'FSQ is open-source alpha software. Evidence is stored locally and may contain private app data. Review it before sharing. AI operations send necessary provider-bound inputs to your configured Provider; this website does not run tests, collect credentials, or submit visitor data.',
    action: 'Read support and stability guidance',
  },
  media: {
    poster: mediaPosterUrl,
    source: './media/v0.5.5-android-strict-replay-demo.mp4',
    destination: publishedVideoUrl,
    captions: captionsUrl,
    captionsDownloadUrl: repositoryFile + '/docs/media/v0.5.5-android-strict-replay-demo.en.srt',
    alt: 'FSQ v0.5.5 Android strict replay cover showing the persistent 0-LLM badge, Stage 4/4 bar, Pro Expense with Team Lunch persisted, and CLI completion summary.',
    caption: 'FSQ v0.5.5 Android strict replay (0:42, burned-in stage overlays + English captions): Goal -> .fsq.yaml contract, bidirectional Markor ↔ Pro Expense execution (26/26 steps, 5 assertions, 0 LLM calls), and offline fsq.report/v1 HTML evidence.',
    provenanceLabel: 'Media sources and review status',
    provenanceUrl: repositoryFile + '/docs/media/v0.5.5-android-demo-provenance.md',
    width: 1920, height: 1080, duration: '0:42',
  } satisfies WebsiteMedia,
  mediaActions: { play: 'Play FSQ v0.5.5 Android strict replay demonstration', video: 'Open MP4 video', captions: 'English captions (.srt)' },
  mediaChrome: { title: 'FSQ v0.5.5 / Android Strict Replay', context: '26/26 steps · 0 LLM calls' },
  footer: {
    credit: 'FSQ · Built by FSQ Lab and the community.', navigationLabel: 'Project links',
    gettingStarted: 'Getting started', security: 'Security', contributing: 'Contribute', license: 'MIT License',
  },
  links: {
    repository, codingAgent: repositoryFile + '/docs/getting-started.md#coding-agent',
    fsqUi: repositoryFile + '/docs/getting-started.md#fsq-ui',
    gettingStarted: repositoryFile + '/docs/getting-started.md',
    chineseGuide: repositoryFile + '/docs/getting-started.zh-CN.md',
    prerequisites: repositoryFile + '/docs/platform-prerequisites.md',
    stability: repositoryFile + '/docs/support-and-stability.md',
    security: repositoryFile + '/SECURITY.md', contributing: repositoryFile + '/CONTRIBUTING.md',
    license: repositoryFile + '/LICENSE', feedback: repository + '/issues/new/choose',
  },
} as const;
