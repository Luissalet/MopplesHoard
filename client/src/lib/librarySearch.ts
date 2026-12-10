import { scopeFrom, type RecallQuery } from '../adapters/mopple';

export function searchParams(search: Record<string, unknown>): URLSearchParams {
  const { query, ...filters } = search;
  const params = new URLSearchParams({ q: String(query ?? '') });
  if (Object.keys(filters).length) params.set('filters', JSON.stringify(filters));
  return params;
}

export function searchFromParams(params: URLSearchParams, pageSize: number): RecallQuery | null {
  const query = params.get('q')?.trim();
  if (!query) return null;
  let filters: Record<string, unknown> = {};
  try {
    filters = JSON.parse(params.get('filters') || '{}') ?? {};
  } catch {
    // A hand-edited address can still run its query.
  }
  const scope = scopeFrom(filters.scope);
  const scopeMode = filters.scope_mode as RecallQuery['scopeMode'];
  return {
    query, scope, scopeMode: scopeMode ?? (scope ? undefined : 'all'),
    kinds: Array.isArray(filters.kinds) ? filters.kinds : [],
    sourceApp: String(filters.source_app ?? ''),
    asOf: String(filters.as_of ?? ''),
    granularity: filters.granularity === 'passage' ? 'passage' : 'document',
    match: (filters.match ?? 'any') as RecallQuery['match'],
    order: filters.order === 'recent' ? 'recent' : 'relevance',
    orderBy: filters.order_by === 'recorded_from' ? 'recorded_from' : 'valid_from',
    perDocument: typeof filters.per_document === 'number' ? filters.per_document : undefined,
    offset: typeof filters.offset === 'number' ? filters.offset : 0,
    limit: typeof filters.limit === 'number' ? filters.limit : pageSize,
    prefix: filters.prefix === true,
    withTitle: filters.with_title === true,
    meta: filters.meta as RecallQuery['meta'],
    locatorPrefix: filters.locator_prefix as RecallQuery['locatorPrefix'],
    locatorPrefixNot: filters.locator_prefix_not as RecallQuery['locatorPrefixNot'],
  };
}

export function metadataInput(meta: RecallQuery['meta']): string {
  return Object.entries(meta ?? {}).map(([key, value]) => {
    const values = Array.isArray(value) ? value : [value];
    return `${key}=${values.map(value => typeof value === 'string' ? '"' + value + '"' : String(value)).join('|')}`;
  }).join('; ');
}
