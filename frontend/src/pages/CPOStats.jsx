import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import { translateApiError } from '../i18n/apiError.js';
import { formatDate, formatDateTime } from '../utils/format.js';
import { RecentSessionsTable } from '../components/RecentSessionsTable.jsx';
import { MenuStatsCard } from '../components/MenuStatsCard.jsx';

export function CPOStats() {
  const [stats, setStats]         = useState(null);
  const [loading, setLoading]     = useState(true);
  const [error, setError]         = useState('');
  const [resetting, setResetting] = useState(false);

  const [actionError, setActionError] = useState('');
  const [deletingId, setDeletingId]   = useState(null);
  const [purgeBefore, setPurgeBefore] = useState('');
  const [purging, setPurging]         = useState(false);
  const [purgeDone, setPurgeDone]     = useState('');

  const { t, i18n } = useTranslation();

  useEffect(() => {
    api.get('/cpo/stats')
      .then(setStats)
      .catch(err => setError(translateApiError(err, t)))
      .finally(() => setLoading(false));
  }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  async function handleReset() {
    if (!globalThis.confirm(t('stats.resetConfirm'))) return;
    setResetting(true);
    setError('');
    try {
      setStats(await api.post('/cpo/stats/reset', {}));
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setResetting(false);
    }
  }

  // Deleting changes every figure on the page, so re-read them all.
  async function handleDeleteSession(row) {
    const date = formatDate(row.session_date, i18n.language);
    if (!globalThis.confirm(t('stats.deleteSessionConfirm', { date }))) return;
    setDeletingId(row.session_id);
    setActionError('');
    setPurgeDone('');
    try {
      await api.delete(`/cpo/sessions/${row.session_id}`);
      setStats(await api.get('/cpo/stats'));
    } catch (err) {
      setActionError(translateApiError(err, t));
    } finally {
      setDeletingId(null);
    }
  }

  async function handlePurge(e) {
    e.preventDefault();
    if (!purgeBefore) return;
    const date = formatDate(purgeBefore, i18n.language);
    if (!globalThis.confirm(t('stats.purgeConfirm', { date }))) return;
    setPurging(true);
    setActionError('');
    setPurgeDone('');
    try {
      const { deleted } = await api.post('/cpo/sessions/purge', { before: purgeBefore });
      setPurgeDone(t('stats.purgeDone', { count: deleted }));
      setStats(await api.get('/cpo/stats'));
    } catch (err) {
      setActionError(translateApiError(err, t));
    } finally {
      setPurging(false);
    }
  }

  if (loading) return <div className="text-soft text-sm">{t('common.loading')}</div>;
  if (error)   return <div className="alert alert-error">{error}</div>;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">{t('stats.title')}</h1>
          <p className="page-subtitle">
            {stats.stats_reset_at
              ? t('stats.countingSince', { date: formatDateTime(stats.stats_reset_at, i18n.language) })
              : t('stats.countingAll')}
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={handleReset}
          disabled={resetting}
        >
          {resetting ? t('stats.resetting') : t('stats.reset')}
        </button>
      </div>

      <div className="stat-cards" style={{ marginBottom: 24 }}>
        <div className="stat-card">
          <div className="stat-label">{t('stats.totalSessions')}</div>
          <div className="stat-value">{stats.total_sessions}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">{t('stats.distinctMembers')}</div>
          <div className="stat-value">{stats.distinct_members}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">{t('stats.distinctPlates')}</div>
          <div className="stat-value">{stats.distinct_plates}</div>
        </div>
      </div>

      <h2 style={{ fontSize: 'var(--font-size-lg)', fontWeight: 600, marginBottom: 12 }}>
        {t('stats.recentSessions')}
      </h2>
      {actionError && (
        <div className="alert alert-error" style={{ marginBottom: 12 }}>{actionError}</div>
      )}
      <RecentSessionsTable
        rows={stats.recent_sessions}
        onDelete={handleDeleteSession}
        busyId={deletingId}
      />

      <h2 style={{ fontSize: 'var(--font-size-lg)', fontWeight: 600, margin: '24px 0 12px' }}>
        {t('stats.byMenu')}
      </h2>
      {stats.menus.length === 0 ? (
        <div className="card card-pad text-soft text-sm">{t('stats.noMenus')}</div>
      ) : (
        <div className="row" style={{ flexWrap: 'wrap', gap: 16, alignItems: 'flex-start' }}>
          {stats.menus.map(menu => (
            <MenuStatsCard key={menu.menu_id} menu={menu} />
          ))}
        </div>
      )}

      {/* Reaches the sessions the table above does not list (it shows five) */}
      <h2 style={{ fontSize: 'var(--font-size-lg)', fontWeight: 600, margin: '24px 0 12px' }}>
        {t('stats.purgeTitle')}
      </h2>
      <form className="card card-pad" style={{ maxWidth: 420 }} onSubmit={handlePurge}>
        <p className="text-xs text-soft" style={{ marginBottom: 12 }}>{t('stats.purgeHint')}</p>
        <div className="form-group" style={{ marginBottom: 12 }}>
          <label className="form-label" htmlFor="purge-before">{t('stats.purgeBefore')}</label>
          <input
            id="purge-before"
            className="form-input"
            type="date"
            required
            value={purgeBefore}
            onChange={e => { setPurgeBefore(e.target.value); setPurgeDone(''); }}
            style={{ maxWidth: 200 }}
          />
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', alignItems: 'center', gap: 12 }}>
          {purgeDone && (
            <span className="text-sm" style={{ color: 'var(--color-accent)' }}>{purgeDone}</span>
          )}
          <button type="submit" className="btn" disabled={purging || !purgeBefore}>
            {purging ? t('stats.purging') : t('stats.purge')}
          </button>
        </div>
      </form>
    </div>
  );
}
