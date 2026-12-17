import { Eye, EyeOff, RefreshCw } from 'lucide-react';
import { useState } from 'react';
import type { ApiErrorBody, KimiRegion } from '../../../api/types';
import type { OpenAIModelsState } from '../hooks/useProviderConfig';

export type ApiKeyProviderType = 'openai' | 'deepseek' | 'google_gemini' | 'kimi';

export interface ApiKeyDraftPayload {
  apiKey: string;
  modelName: string;
  region?: KimiRegion | '';
}

interface ApiKeyProviderMeta {
  idPrefix: string;
  title: string;
  requiresRegion?: boolean;
  modelRuleHint?: string;
  dirtyHelpText: string;
  monoModelValue?: boolean;
}

const API_KEY_PROVIDER_META: Record<ApiKeyProviderType, ApiKeyProviderMeta> = {
  openai: {
    idPrefix: 'openai',
    title: 'OpenAI configuration',
    dirtyHelpText: 'A model selection is required before saving.',
  },
  deepseek: {
    idPrefix: 'deepseek',
    title: 'DeepSeek configuration',
    modelRuleHint: 'deepseek-flash / Flash V4.1+ / Pro V4+ only; no extra suffixes.',
    dirtyHelpText: 'A model selection is required before saving.',
  },
  google_gemini: {
    idPrefix: 'gemini',
    title: 'Google Gemini configuration',
    dirtyHelpText: 'A model selection is required before saving.',
  },
  kimi: {
    idPrefix: 'kimi',
    title: 'Kimi configuration',
    requiresRegion: true,
    modelRuleHint: 'Stable K3+ only; no prerelease, latest, or dated models.',
    dirtyHelpText: 'Load models for this region and API key, then select a model before saving.',
    monoModelValue: true,
  },
};

interface ApiKeyConfigFormProps {
  providerType: ApiKeyProviderType;
  draft: ApiKeyDraftPayload;
  configured: boolean;
  dirty: boolean;
  models: OpenAIModelsState;
  savePending: boolean;
  blocked: boolean;
  saveError: ApiErrorBody | null;
  canTest: boolean;
  testPending: boolean;
  onChange: (draft: ApiKeyDraftPayload) => void;
  onLoadModels: () => void;
  onSave: () => void;
  onCancel: () => void;
  onChangeProvider: () => void;
  onTest: () => void;
}

export function ApiKeyConfigForm(props: ApiKeyConfigFormProps) {
  const [keyVisible, setKeyVisible] = useState(false);
  const meta = API_KEY_PROVIDER_META[props.providerType];
  const loading = props.models.state === 'loading';
  const models = props.models.data?.models ?? [];
  const hasModels = props.models.state === 'ready' && models.length > 0;
  const offered = hasModels && models.some(model => model.id === props.draft.modelName);
  const locked = props.savePending || props.blocked;
  const regionReady = !meta.requiresRegion || Boolean(props.draft.region);
  const canLoad = !locked && !loading && regionReady && Boolean(props.draft.apiKey.trim());
  const canSave = props.dirty && offered && regionReady && Boolean(props.draft.apiKey.trim()) && !locked;
  const titleId = `${meta.idPrefix}-config-title`;
  const regionId = `${meta.idPrefix}-region`;
  const apiKeyId = `${meta.idPrefix}-api-key`;
  const modelId = `${meta.idPrefix}-model`;
  const modelRuleId = `${meta.idPrefix}-model-rule`;

  return <section className="config-editor" aria-labelledby={titleId}>
    <div className="config-section-heading">
      <div><p className="config-eyebrow">{props.configured ? 'Active provider' : 'New provider'}</p><h1 id={titleId}>{meta.title}</h1></div>
      <button className="button" type="button" disabled={locked} onClick={() => { setKeyVisible(false); props.onChangeProvider(); }}>Change provider</button>
    </div>
    <form className="config-form" aria-busy={props.savePending} onSubmit={event => { event.preventDefault(); if (canSave) { setKeyVisible(false); props.onSave(); } }}>
      {meta.requiresRegion && <div className="config-field">
        <label htmlFor={regionId}>Region</label>
        <select
          id={regionId}
          required
          value={props.draft.region ?? ''}
          disabled={locked}
          onChange={event => props.onChange({ ...props.draft, region: event.target.value as KimiRegion | '', modelName: '' })}
        >
          <option value="">Select a region</option>
          <option value="cn">China</option>
          <option value="global">Global</option>
        </select>
        <small>Use the region where this Kimi API key was created.</small>
      </div>}
      <div className="config-field">
        <label htmlFor={apiKeyId}>API key</label>
        <span className="config-secret-input">
          <input
            id={apiKeyId}
            required
            autoComplete="off"
            type={keyVisible ? 'text' : 'password'}
            value={props.draft.apiKey}
            disabled={locked}
            onChange={event => {
              setKeyVisible(false);
              props.onChange({ ...props.draft, modelName: '', apiKey: event.target.value });
            }}
          />
          <button
            className="config-icon-button"
            type="button"
            disabled={locked}
            aria-label={`${keyVisible ? 'Hide' : 'Show'} API key`}
            title={`${keyVisible ? 'Hide' : 'Show'} API key`}
            onClick={() => setKeyVisible(visible => !visible)}
          >
            {keyVisible ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
          </button>
        </span>
      </div>
      <div className="config-model-actions">
        <button className="button" type="button" disabled={!canLoad} onClick={props.onLoadModels}>
          <RefreshCw size={16} aria-hidden="true" />
          {loading ? 'Loading models...' : props.models.state === 'error' || (props.models.state === 'ready' && models.length === 0) ? 'Retry models' : 'Load models'}
        </button>
        {loading && <span role="status">Loading available models...</span>}
      </div>
      {props.models.error && <div className="config-error" role="alert"><strong>{props.models.error.message}</strong><span>{props.models.error.action}</span></div>}
      {props.models.state === 'ready' && models.length === 0 && <div className="config-error" role="status"><strong>No eligible models are available.</strong><span>Retry model discovery or use another provider.</span></div>}
      {meta.modelRuleHint ? <div className="config-field">
        <div className="config-model-heading">
          {hasModels ? <label htmlFor={modelId}>Model</label> : <span>Model</span>}
          <small id={modelRuleId}>{meta.modelRuleHint}</small>
        </div>
        {hasModels ? <select id={modelId} aria-describedby={modelRuleId} required value={props.draft.modelName} disabled={locked} onChange={event => props.onChange({ ...props.draft, modelName: event.target.value })}>
          <option value="">Select a model</option>
          {models.map(model => <option key={model.id} value={model.id}>{model.name}</option>)}
        </select> : props.draft.modelName && <p className={meta.monoModelValue ? 'config-model-value mono' : 'config-model-value'}>{props.draft.modelName}</p>}
      </div> : hasModels ? <div className="config-field">
        <label htmlFor={modelId}>Model</label>
        <select id={modelId} required value={props.draft.modelName} disabled={locked} onChange={event => props.onChange({ ...props.draft, modelName: event.target.value })}>
          <option value="">Select a model</option>
          {models.map(model => <option key={model.id} value={model.id}>{model.name}</option>)}
        </select>
      </div> : props.draft.modelName && <dl className="provider-details"><div><dt>Model</dt><dd>{props.draft.modelName}</dd></div></dl>}
      {props.saveError && <div className="config-error" role="alert"><strong>{props.saveError.message}</strong><span>{props.saveError.action}</span></div>}
      {props.dirty && !offered && !loading && <p className="field-help">{meta.dirtyHelpText}</p>}
      {props.savePending && <p role="status">Saving configuration...</p>}
      <div className="config-form-actions">
        <button className="button" type="button" disabled={locked} onClick={() => { setKeyVisible(false); props.onCancel(); }}>Cancel</button>
        <button className="button button--primary" type="submit" disabled={!canSave}>{props.savePending ? 'Saving...' : 'Save changes'}</button>
      </div>
    </form>
    {props.configured && <div className="config-test-actions"><div><strong>Connection check</strong><span>{props.dirty ? 'Unsaved changes' : 'Saved configuration'}</span></div><button className="button" type="button" disabled={!props.canTest} onClick={props.onTest}>{props.testPending ? 'Testing...' : 'Test connection'}</button></div>}
  </section>;
}
