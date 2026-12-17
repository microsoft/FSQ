import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { controlPlaneClient, toApiError } from '../../api/controlPlaneClient';
import type { ApiErrorBody, QuickTestPlatformId, QuickTestSaveCaseResponse } from '../../api/types';

interface SaveCaseModalProps {
  open: boolean;
  runId: string;
  requestId: string;
  platform: QuickTestPlatformId;
  initialModule?: string;
  initialSlug?: string;
  returnFocusTo: HTMLElement | null;
  onClose: () => void;
  onSaved: (result: QuickTestSaveCaseResponse) => void;
}

const SEGMENT_HINT = 'Lowercase kebab-case (a-z, 0-9, hyphens).';

export function SaveCaseModal({
  open,
  runId,
  requestId,
  platform,
  initialModule = '',
  initialSlug = '',
  returnFocusTo,
  onClose,
  onSaved,
}: SaveCaseModalProps) {
  const titleId = useId();
  const moduleId = useId();
  const slugId = useId();
  const configId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const moduleInputRef = useRef<HTMLInputElement | null>(null);
  const [moduleValue, setModuleValue] = useState(initialModule);
  const [slugValue, setSlugValue] = useState(initialSlug);
  const [updateProjectConfig, setUpdateProjectConfig] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [suggestionNote, setSuggestionNote] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const userEditedModule = useRef(false);
  const userEditedSlug = useRef(false);

  useEffect(() => {
    if (!open) return;
    userEditedModule.current = false;
    userEditedSlug.current = false;
    setModuleValue(initialModule);
    setSlugValue(initialSlug);
    setUpdateProjectConfig(false);
    setError(null);
    setSuggestionNote(null);
    setSuggesting(true);
    window.setTimeout(() => moduleInputRef.current?.focus(), 0);

    const controller = new AbortController();
    void controlPlaneClient.suggestQuickTestCaseName({ runId, requestId }, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        if (result.suggested) {
          if (!userEditedModule.current && result.module) setModuleValue(result.module);
          if (!userEditedSlug.current && result.slug) setSlugValue(result.slug);
          setSuggestionNote('Suggested automatically from this run. You can edit either field.');
        } else {
          setSuggestionNote(result.reason ?? 'Automatic naming is unavailable; enter a module and case name manually.');
        }
      })
      .catch(caught => {
        if (controller.signal.aborted) return;
        const apiError = toApiError(caught);
        if (apiError.code !== 'aborted') {
          setSuggestionNote('Automatic naming is unavailable; enter a module and case name manually.');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setSuggesting(false);
      });

    return () => {
      controller.abort();
      if (returnFocusTo && document.contains(returnFocusTo)) {
        returnFocusTo.focus();
      }
    };
  }, [open, runId, requestId, initialModule, initialSlug, returnFocusTo]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !saving) {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === 'Tab' && dialogRef.current) {
        const focusables = [...dialogRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )];
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const activeEl = document.activeElement as HTMLElement | null;
        if (event.shiftKey && (activeEl === first || !dialogRef.current.contains(activeEl))) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (activeEl === last || !dialogRef.current.contains(activeEl))) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, saving, onClose]);

  if (!open) return null;

  const trimmedModule = moduleValue.trim();
  const trimmedSlug = slugValue.trim();
  const previewPath = `fsq-tests/${platform}/${trimmedModule || '<module>'}/${trimmedSlug || '<case-name>'}.fsq.yaml`;
  const canSubmit = Boolean(trimmedModule && trimmedSlug) && !saving;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSaving(true);
    setError(null);
    try {
      const result = await controlPlaneClient.saveQuickTestCase({
        runId,
        requestId,
        module: trimmedModule,
        slug: trimmedSlug,
        updateProjectConfig,
      });
      onSaved(result);
      onClose();
    } catch (caught) {
      setError(toApiError(caught));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="quick-test-modal-backdrop" role="presentation" onClick={event => { if (event.target === event.currentTarget && !saving) onClose(); }}>
      <div ref={dialogRef} className="quick-test-modal" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <header className="quick-test-modal-header">
          <div>
            <h2 id={titleId}>Save Case</h2>
            <p className="quick-test-modal-subtitle">Write this passing recording into the current project.</p>
          </div>
          <button className="button button--compact" type="button" onClick={onClose} disabled={saving} aria-label="Close Save Case dialog">
            Close
          </button>
        </header>

        <form className="quick-test-modal-form" onSubmit={event => void handleSubmit(event)}>
          <div className="quick-test-modal-status" role="status" aria-live="polite">
            {suggesting ? 'Generating module and case name suggestion… You can type immediately.' : suggestionNote}
          </div>

          <div className="quick-test-modal-field">
            <label htmlFor={moduleId}>Module</label>
            <input
              id={moduleId}
              ref={moduleInputRef}
              type="text"
              value={moduleValue}
              placeholder="e.g. settings"
              autoComplete="off"
              onChange={event => { userEditedModule.current = true; setModuleValue(event.target.value); }}
            />
            <span className="quick-test-field-hint">{SEGMENT_HINT}</span>
          </div>

          <div className="quick-test-modal-field">
            <label htmlFor={slugId}>Case name</label>
            <input
              id={slugId}
              type="text"
              value={slugValue}
              placeholder="e.g. edge-canary-dark-mode"
              autoComplete="off"
              onChange={event => { userEditedSlug.current = true; setSlugValue(event.target.value); }}
            />
            <span className="quick-test-field-hint">{SEGMENT_HINT}</span>
          </div>

          <div className="quick-test-modal-preview">
            <span className="quick-test-modal-preview-label">Destination</span>
            <code>{previewPath}</code>
          </div>

          <label className="quick-test-checkbox" htmlFor={configId}>
            <input
              id={configId}
              type="checkbox"
              checked={updateProjectConfig}
              onChange={event => setUpdateProjectConfig(event.target.checked)}
            />
            <span>Save target &amp; sandbox defaults to fsq.yaml</span>
          </label>

          {error && (
            <div className="error-box" role="alert">
              <strong>{error.message}</strong>
              {error.action && <p>{error.action}</p>}
            </div>
          )}

          <footer className="quick-test-modal-actions">
            <button className="button" type="button" onClick={onClose} disabled={saving}>Cancel</button>
            <button className="button button--primary" type="submit" disabled={!canSubmit}>
              {saving ? 'Saving…' : 'Save Case'}
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}
