import { Fragment } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { SortableTh } from './SortableTh.jsx';
import { sortRows } from '../utils/tableSort.js';

function notesText(row) {
  return (row.comments ?? [])
    .map(c => c.count > 1 ? `${c.text} (×${c.count})` : c.text)
    .join(', ');
}

function rowKey(row) {
  return `${row.menu_id ?? ''}-${row.pizza_name}`;
}

export function PizzeriaSummaryTable({
  rows, totalOrders, totalPrice, currency,
  sortKey = 'pizza_name', sortDir = 'asc', onSort,
}) {
  const { t } = useTranslation();

  if (rows.length === 0) {
    return (
      <div className="card card-pad text-soft text-sm">
        {t('dashboard.noOrdersShort')}
      </div>
    );
  }

  const maxCount = Math.max(...rows.map(r => r.count), 1);

  const sortConfig = {
    pizza_name:  row => row.pizza_name,
    count:       row => row.count,
    total_price: row => row.total_price,
    comments:    notesText,
  };

  const th = (label, key, align) => (
    <SortableTh label={label} sortKey={key} activeKey={sortKey} dir={sortDir} onSort={onSort} align={align} />
  );

  function dataRow(row) {
    return (
      <tr key={rowKey(row)}>
        <td>{row.pizza_name}</td>
        <td>
          <div className="row" style={{ gap: 8, alignItems: 'center' }}>
            <span className="mono" style={{ width: 24, textAlign: 'right' }}>{row.count}</span>
            <div className="pizzeria-bar" style={{
              flex: 1, maxWidth: 160, height: 10,
              background: 'var(--color-surface)',
              border: '1px solid var(--color-border)',
              borderRadius: 10, overflow: 'hidden',
            }}>
              <div style={{
                height: '100%',
                width: `${(row.count / maxCount) * 100}%`,
                background: 'var(--color-accent)',
                borderRadius: 999,
              }} />
            </div>
          </div>
        </td>
        <td className="mono" style={{ textAlign: 'right' }}>{row.total_price.toFixed(2)}</td>
        <td className="text-soft text-sm" style={{ maxWidth: 220, wordBreak: 'break-word' }}>
          {notesText(row) || '—'}
        </td>
      </tr>
    );
  }

  // Split into one section per menu only when the session actually served
  // more than one — each is typically a different pizzeria, so the CPO can
  // hand each vendor just their own section. A single-menu summary (the
  // common case) renders exactly as before: one flat table, no subtotal.
  const menuNames = [...new Set(rows.map(r => r.menu_name ?? ''))].sort((a, b) => a.localeCompare(b));
  const multiMenu = menuNames.length > 1;

  const sections = multiMenu
    ? menuNames.map(name => {
        const menuRows = rows.filter(r => (r.menu_name ?? '') === name);
        return {
          name,
          rows: sortRows(menuRows, sortKey, sortDir, sortConfig),
          count: menuRows.reduce((s, r) => s + r.count, 0),
          total: menuRows.reduce((s, r) => s + r.total_price, 0),
        };
      })
    : [{ name: null, rows: sortRows(rows, sortKey, sortDir, sortConfig), count: totalOrders, total: totalPrice }];

  return (
    <div className="card table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            {th(t('dashboard.colPlate'), 'pizza_name')}
            {th(t('dashboard.colCount'), 'count')}
            {th(t('dashboard.colTotal', { currency: currency ?? '' }), 'total_price', 'right')}
            {th(t('dashboard.colNotes'), 'comments')}
          </tr>
        </thead>
        <tbody>
          {sections.map(section => (
            <Fragment key={section.name ?? 'all'}>
              {multiMenu && (
                <tr key={`${section.name}-header`} style={{ background: 'var(--color-surface)' }}>
                  <td colSpan={4} style={{ fontWeight: 700 }}>{section.name}</td>
                </tr>
              )}
              {section.rows.map(dataRow)}
              {multiMenu && (
                <tr key={`${section.name}-subtotal`} style={{ fontWeight: 600 }}>
                  <td>{t('dashboard.totalRow')}</td>
                  <td className="mono">{section.count}</td>
                  <td className="mono" style={{ textAlign: 'right' }}>{section.total.toFixed(2)}</td>
                  <td />
                </tr>
              )}
            </Fragment>
          ))}
          <tr style={{ fontWeight: 700, background: 'var(--color-surface)' }}>
            <td>{t('dashboard.totalRow')}</td>
            <td className="mono">{totalOrders}</td>
            <td className="mono" style={{ textAlign: 'right' }}>{totalPrice.toFixed(2)}</td>
            <td />
          </tr>
        </tbody>
      </table>
    </div>
  );
}

const rowShape = PropTypes.shape({
  menu_id:     PropTypes.string,
  menu_name:   PropTypes.string,
  pizza_name:  PropTypes.string.isRequired,
  count:       PropTypes.number.isRequired,
  total_price: PropTypes.number.isRequired,
  comments:    PropTypes.arrayOf(PropTypes.shape({
    text:  PropTypes.string.isRequired,
    count: PropTypes.number.isRequired,
  })),
});

PizzeriaSummaryTable.propTypes = {
  rows:        PropTypes.arrayOf(rowShape).isRequired,
  totalOrders: PropTypes.number.isRequired,
  totalPrice:  PropTypes.number.isRequired,
  currency:    PropTypes.string.isRequired,
  sortKey:     PropTypes.string,
  sortDir:     PropTypes.oneOf(['asc', 'desc']),
  onSort:      PropTypes.func,
};
