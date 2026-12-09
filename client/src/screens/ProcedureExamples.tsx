import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import { Button, EmptyState } from '../components';
import { t } from '../i18n';
import { ALL_SCOPES, ScopeSelect, scopeLabel, scopeRequest } from './ScopeSelect';
import type { RevisionRef } from './RevisionLineage';

interface Example {
  uri: string;
  scope: Scope;
  goal: string;
  result_kind: string;
  procedure: RevisionRef;
  run: RevisionRef;
  output: RevisionRef;
  checks: { key: string; field: string; op: string; expected: unknown }[];
}

export function ProcedureExamples() {
  const [scope, setScope] = useState(ALL_SCOPES);
  const [items, setItems] = useState<Example[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const selection = scopeRequest(scope);
    setBusy(true);
    setFailed(false);
    try {
      const result = await postJson<{items: Example[]}>('/api/store/procedure_examples', {
        scope: selection.scope,
        scope_mode: selection.scopeMode,
        goal: String(data.get('goal') ?? '').trim(),
        result_kind: String(data.get('kind') ?? '').trim() || null,
      });
      setItems(result.items);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label={t('Run examples')} data-testid="procedure-examples">
      <form className="mp-filters" onSubmit={(event) => void search(event)}>
        <label>{t('Goal')} <input name="goal" type="search" /></label>
        <label>{t('Result type')} <input name="kind" /></label>
        <ScopeSelect value={scope} onChange={setScope} prefix="examples" />
        <Button type="submit" variant="primary" label={t('Search')} loading={busy} />
      </form>
      {failed && <p role="alert">{t('Run examples could not be loaded.')}</p>}
      {!items && !busy && !failed && <p className="fs-muted">{t('Search for an objective or leave it blank to see recent examples.')}</p>}
      {items && items.length === 0 && !busy && !failed && <EmptyState title={t('No checked runs found')} body={t('Try another goal or scope.')} />}
      {!!items?.length && (
        <ul className="mp-list" aria-busy={busy}>
          {items.map(example => (
            <li className="mp-source hoard-card" key={example.uri}>
              <article>
                <h2>{example.goal}</h2>
                <p className="fs-muted">{t(example.result_kind)} · {scopeLabel(example.scope)}</p>
                <ul className="mp-item__linklist">
                  {([['Procedure', example.procedure], ['Run', example.run], ['Result', example.output]] as const).map(([label, ref]) => (
                    <li key={label}>
                      <Link to={itemHref(ref.uri, example.scope, ref.locator, ref.revision)}>{t(label)}</Link>
                      <span className="fs-muted">{t('Revision {revision}', { revision: ref.revision })}</span>
                    </li>
                  ))}
                </ul>
                <details>
                  <summary>{t('Passed checks')}</summary>
                  <ul>
                    {example.checks.map((check, index) => (
                      <li key={index}>{check.key} · {check.field} {check.op} {String(check.expected)}</li>
                    ))}
                  </ul>
                </details>
              </article>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
