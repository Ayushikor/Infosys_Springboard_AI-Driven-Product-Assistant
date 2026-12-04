import { useMemo, useState } from 'react';
import { Plus, Pencil, Trash2, Search, AlertTriangle } from 'lucide-react';
import { apiClient } from '../api/apiClient';
import { useAppData } from '../context/AppDataContext';
import { computeRice } from '../utils/riceScore';
import Badge from '../components/common/Badge';
import Button from '../components/common/Button';
import Input from '../components/common/Input';
import Modal from '../components/common/Modal';
import EmptyState from '../components/common/EmptyState';

const STATUSES = ['Backlog', 'Planned', 'In Progress', 'In Review', 'Completed'];
const EMPTY = { name: '', theme: '', reach: '', impact: 1, confidence: 0.8, effort: '', status: 'Backlog', description: '' };
const IMPACT_LABEL = { 3: 'Massive (3)', 2: 'High (2)', 1: 'Medium (1)', 0.5: 'Low (0.5)', 0.25: 'Minimal (0.25)' };

export default function Prioritization() {
  const { raw, derived, loading, error, refresh, analysis } = useAppData();
  const [search, setSearch] = useState('');
  const [priorityFilter, setPriorityFilter] = useState('');
  const [sortDir, setSortDir] = useState('desc');
  const [modal, setModal] = useState(null); // { mode: 'create' | 'edit', feature? }
  const [confirmDel, setConfirmDel] = useState(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);

  // AI recommendations from the most recent Complete Product Analysis.
  // These are intentionally displayed separately from the manual RICE feature collection.
  const latestRun = analysis?.latest || {};
  const completeResult =
    latestRun.complete_analysis || latestRun.data?.complete_analysis ||
    latestRun.result?.complete_analysis || latestRun.data || latestRun.result || latestRun;
  const aiPrioritization =
    completeResult.prioritization || completeResult.analysis?.prioritization ||
    latestRun.prioritization || {};
  const aiPrioritizationResult = aiPrioritization.result || aiPrioritization.data || aiPrioritization;
  const aiFeatures = Array.isArray(aiPrioritizationResult.prioritized_features)
    ? aiPrioritizationResult.prioritized_features
    : Array.isArray(aiPrioritizationResult.features)
      ? aiPrioritizationResult.features
      : [];
  const aiSummary = aiPrioritizationResult.summary || {};

  const rows = useMemo(() => {
    if (!derived) return [];
    const q = search.trim().toLowerCase();
    return derived.prioritized
      .filter((f) => !q || f.name.toLowerCase().includes(q) || f.theme.toLowerCase().includes(q))
      .filter((f) => !priorityFilter || f.priority === priorityFilter)
      .sort((a, b) => (sortDir === 'desc' ? b.rice - a.rice : a.rice - b.rice));
  }, [derived, search, priorityFilter, sortDir]);

  const onDelete = async () => {
    setBusy(true);
    const res = await apiClient.prioritization.remove(confirmDel.id);
    setBusy(false);
    setConfirmDel(null);
    await refresh();
    setToast({ type: res.success ? 'success' : 'error', text: res.success ? 'Feature deleted.' : res.message });
  };

  const onStatusChange = async (id, status) => {
    const res = await apiClient.prioritization.update(id, { status });
    await refresh();
    if (!res.success) setToast({ type: 'error', text: res.message });
  };

  if (loading) return <div className="card h-64 animate-pulse" />;
  if (error) return <EmptyState title="Could not load features" description={error} />;
  if (!raw) return null;

  const themeNames = raw.themes.map((t) => t.name);

  return (
    <div className="space-y-4">
      {toast && (
        <div role="status" className={`flex items-center justify-between rounded-lg border p-3 text-sm ${toast.type === 'error' ? 'border-rose-200 bg-rose-50 text-rose-700' : 'border-emerald-200 bg-emerald-50 text-emerald-700'}`}>
          {toast.text}<button onClick={() => setToast(null)} className="text-xs underline">Dismiss</button>
        </div>
      )}

      <div className="card flex flex-wrap items-end gap-3 p-4">
        <div className="relative min-w-[220px] flex-1">
          <Search size={15} className="absolute left-3 top-[34px] text-navy-500" />
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search features or themes" className="input pl-9" aria-label="Search features" />
        </div>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-navy-500" htmlFor="pf">Priority</label>
          <select id="pf" value={priorityFilter} onChange={(e) => setPriorityFilter(e.target.value)} className="input py-2">
            <option value="">All</option><option>High</option><option>Medium</option><option>Low</option>
          </select>
        </div>
        <Button variant="outline" onClick={() => setSortDir((d) => (d === 'desc' ? 'asc' : 'desc'))}>RICE {sortDir === 'desc' ? '↓' : '↑'}</Button>
        <Button onClick={() => setModal({ mode: 'create' })}><Plus size={16} />Add feature</Button>
      </div>

      {aiFeatures.length > 0 && (
        <section className="card overflow-hidden">
          <div className="border-b border-slate-200 p-4 dark:border-navy-700">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold">AI Feature Prioritization</h2>
                <p className="mt-1 text-sm text-navy-500">Ranked recommendations from the latest Complete Product Analysis. These are AI weighted scores, not the manual RICE scores below.</p>
              </div>
              <Badge tone="info">{aiFeatures.length} recommendations</Badge>
            </div>
            {aiSummary.recommended_focus && (
              <div className="mt-3 rounded-lg bg-indigo-50 p-3 text-sm dark:bg-indigo-500/10">
                <strong>Recommended focus:</strong> {aiSummary.recommended_focus}
              </div>
            )}
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-navy-500 dark:bg-navy-900/40">
                <tr>{['Rank','Feature','Priority','Release','AI Score','Rationale'].map((h) => <th key={h} className="px-4 py-3 font-semibold">{h}</th>)}</tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-700">
                {aiFeatures.map((f, i) => (
                  <tr key={f.feature_id || i}>
                    <td className="px-4 py-3 font-semibold">#{f.rank ?? i + 1}</td>
                    <td className="px-4 py-3"><p className="font-medium">{f.feature_name || f.name || f.feature_id}</p><p className="text-xs text-navy-500">{f.description}</p></td>
                    <td className="px-4 py-3 whitespace-nowrap"><Badge tone={(String(f.priority || '').includes('Critical') || String(f.priority || '').includes('P0')) ? 'high' : (String(f.priority || '').includes('High') || String(f.priority || '').includes('P1')) ? 'high' : 'medium'}>{f.priority || 'Unclassified'}</Badge></td>
                    <td className="px-4 py-3 whitespace-nowrap">{f.recommended_release || '—'}</td>
                    <td className="px-4 py-3 font-semibold tabular-nums">{f.score?.weighted_score ?? '—'}</td>
                    <td className="px-4 py-3 min-w-[260px]"><p>{f.rationale || f.business_justification || '—'}</p></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <div className="card overflow-hidden">
        {rows.length === 0 ? (
          <EmptyState title={raw.features.length ? 'No features match' : 'No features yet'} description={raw.features.length ? 'Adjust your filters.' : 'Add a feature to start scoring.'} action={!raw.features.length && <Button onClick={() => setModal({ mode: 'create' })}>Add feature</Button>} />
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-navy-500 dark:bg-navy-900/40">
                <tr>
                  {['Feature', 'Theme', 'Reach', 'Impact', 'Confidence', 'Effort', 'RICE Score', 'Priority', 'Status', 'Actions'].map((h) => (
                    <th key={h} className={`whitespace-nowrap px-4 py-3 font-semibold ${h === 'Actions' ? 'sticky right-0 z-20 bg-slate-50 shadow-[-8px_0_12px_-8px_rgba(0,0,0,0.25)] dark:bg-navy-900' : ''}`}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-700">
                {rows.map((f) => (
                  <tr key={f.id} className={`transition hover:bg-slate-50 dark:hover:bg-navy-700/50 ${f.priority === 'High' ? 'bg-slate-50 dark:bg-navy-800/50' : ''}`}>
                    <td className="max-w-[220px] px-4 py-3">
                      <p className="truncate font-medium">{f.name}</p>
                      {f.description && <p className="truncate text-xs text-navy-500">{f.description}</p>}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-navy-500">{f.theme}</td>
                    <td className="px-4 py-3 tabular-nums">{f.reach.toLocaleString()}</td>
                    <td className="px-4 py-3 tabular-nums">{f.impact}</td>
                    <td className="px-4 py-3 tabular-nums">{Math.round(f.confidence * 100)}%</td>
                    <td className="px-4 py-3 tabular-nums">{f.effort}</td>
                    <td className="px-4 py-3 font-semibold tabular-nums">{f.riceError ? <span className="text-rose-600" title={f.riceError}>Invalid</span> : f.rice.toLocaleString()}</td>
                    <td className="px-4 py-3"><Badge tone={f.priority.toLowerCase()}>{f.priority}</Badge></td>
                    <td className="px-4 py-3">
                      <select value={f.status} onChange={(e) => onStatusChange(f.id, e.target.value)} className="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs dark:border-navy-700 dark:bg-navy-900" aria-label={`Status for ${f.name}`}>
                        {STATUSES.map((s) => <option key={s}>{s}</option>)}
                      </select>
                    </td>
                    <td className={`sticky right-0 z-10 px-4 py-3 shadow-[-8px_0_12px_-8px_rgba(0,0,0,0.2)] ${f.priority === 'High' ? 'bg-slate-50 dark:bg-navy-800' : 'bg-white dark:bg-navy-800'}`}>
                      <div className="flex min-w-[88px] items-center justify-center gap-2">
                        <button
                          type="button"
                          onClick={() => setModal({ mode: 'edit', feature: f })}
                          aria-label={`Edit ${f.name}`}
                          title="Edit feature"
                          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-slate-300 bg-white text-slate-700 opacity-100 shadow-sm transition-colors hover:border-indigo-400 hover:bg-indigo-50 hover:text-indigo-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 dark:border-navy-600 dark:bg-navy-900 dark:text-slate-100 dark:hover:border-indigo-400 dark:hover:bg-navy-700 dark:hover:text-white"
                        >
                          <Pencil
                            size={17}
                            strokeWidth={2.25}
                            aria-hidden="true"
                            className="block shrink-0"
                          />
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDel(f)}
                          aria-label={`Delete ${f.name}`}
                          title="Delete feature"
                          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-rose-200 bg-white text-rose-600 opacity-100 shadow-sm transition-colors hover:border-rose-400 hover:bg-rose-50 hover:text-rose-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500 dark:border-rose-900 dark:bg-navy-900 dark:text-rose-400 dark:hover:bg-rose-950 dark:hover:text-rose-300"
                        >
                          <Trash2
                            size={17}
                            strokeWidth={2.25}
                            aria-hidden="true"
                            className="block shrink-0"
                          />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <p className="text-xs text-navy-500">RICE = (Reach × Impact × Confidence) ÷ Effort. Priority buckets are based on rank: top third High, middle third Medium, rest Low.</p>

      {modal && <FeatureModal mode={modal.mode} feature={modal.feature} themes={themeNames} onClose={() => setModal(null)} onSaved={async (msg) => { setModal(null); await refresh(); setToast({ type: 'success', text: msg }); }} />}

      <Modal open={!!confirmDel} onClose={() => setConfirmDel(null)} title="Delete feature" footer={<>
        <Button variant="outline" onClick={() => setConfirmDel(null)}>Cancel</Button>
        <Button variant="danger" loading={busy} onClick={onDelete}>Delete</Button>
      </>}>
        <div className="flex gap-3 text-sm"><AlertTriangle size={20} className="shrink-0 text-rose-600" /><p>Delete <strong>{confirmDel?.name}</strong>? Linked PRDs and roadmap items are kept.</p></div>
      </Modal>
    </div>
  );
}

function FeatureModal({ mode, feature, themes, onClose, onSaved }) {
  const [form, setForm] = useState(() => feature ? { ...feature } : { ...EMPTY, theme: themes[0] || '' });
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState(false);
  const [serverErr, setServerErr] = useState('');

  const set = (k) => (e) => { setForm((f) => ({ ...f, [k]: e.target.value })); setErrors((er) => ({ ...er, [k]: undefined })); };

  // Live RICE preview. Uses the same function as the table, so the preview always matches the saved score.
  const preview = computeRice({ reach: form.reach, impact: Number(form.impact), confidence: Number(form.confidence), effort: form.effort });

  const validate = () => {
    const e = {};
    if (!String(form.name).trim()) e.name = 'Name is required.';
    if (form.reach === '' || Number(form.reach) < 0) e.reach = 'Reach must be 0 or greater.';
    const c = Number(form.confidence);
    if (Number.isNaN(c) || c < 0 || c > 1) e.confidence = 'Confidence must be between 0 and 1.';
    if (form.effort === '' || Number(form.effort) <= 0) e.effort = 'Effort must be greater than 0 to avoid division by zero.';
    return e;
  };

  const submit = async (ev) => {
    ev.preventDefault();
    const e = validate();
    setErrors(e);
    if (Object.keys(e).length) return;
    setBusy(true);
    const payload = { ...form, reach: Number(form.reach), impact: Number(form.impact), confidence: Number(form.confidence), effort: Number(form.effort) };
    const res = mode === 'edit' ? await apiClient.prioritization.update(feature.id, payload) : await apiClient.prioritization.create(payload);
    setBusy(false);
    if (res.success) onSaved(mode === 'edit' ? 'Feature updated. RICE recalculated.' : 'Feature added.');
    else setServerErr(res.message);
  };

  return (
    <Modal open onClose={onClose} title={mode === 'edit' ? 'Edit feature' : 'Add feature'} wide footer={<>
      <Button variant="outline" onClick={onClose}>Cancel</Button>
      <Button type="submit" form="feature-form" loading={busy}>{mode === 'edit' ? 'Save' : 'Add feature'}</Button>
    </>}>
      <form id="feature-form" onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
        <Input label="Feature name" value={form.name} onChange={set('name')} error={errors.name} className="sm:col-span-2" />
        <div>
          <label className="mb-1.5 block text-sm font-medium" htmlFor="theme">Theme</label>
          <select id="theme" value={form.theme} onChange={set('theme')} className="input">
            {themes.map((t) => <option key={t}>{t}</option>)}
          </select>
        </div>
        <div>
          <label className="mb-1.5 block text-sm font-medium" htmlFor="status">Status</label>
          <select id="status" value={form.status} onChange={set('status')} className="input">
            {STATUSES.map((s) => <option key={s}>{s}</option>)}
          </select>
        </div>
        <Input label="Reach (users / quarter)" type="number" min="0" value={form.reach} onChange={set('reach')} error={errors.reach} />
        <div>
          <label className="mb-1.5 block text-sm font-medium" htmlFor="impact">Impact</label>
          <select id="impact" value={form.impact} onChange={set('impact')} className="input">
            {Object.entries(IMPACT_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
        <Input label="Confidence (0–1)" type="number" step="0.05" min="0" max="1" value={form.confidence} onChange={set('confidence')} error={errors.confidence} hint="e.g. 0.8 = 80% confident" />
        <Input label="Effort (person-weeks)" type="number" step="0.5" min="0.1" value={form.effort} onChange={set('effort')} error={errors.effort} />
        <div className="rounded-lg bg-indigo-50 p-3 text-sm dark:bg-indigo-500/10 sm:col-span-2">
          <span className="text-navy-500">RICE preview: </span>
          <span className="font-semibold">{preview.error ? preview.error : preview.score.toLocaleString()}</span>
        </div>
        <div className="sm:col-span-2">
          <label className="mb-1.5 block text-sm font-medium" htmlFor="desc">Description</label>
          <textarea id="desc" rows={2} value={form.description} onChange={set('description')} className="input" />
        </div>
        {serverErr && <p role="alert" className="text-sm text-rose-600 sm:col-span-2">{serverErr}</p>}
      </form>
    </Modal>
  );
}
