"""TEST ONLY: read-only, privacy-minimizing dashboard of locally recorded issues."""

async def overview(pool,admin_id):
    counts=await pool.fetchrow('''SELECT
     (SELECT count(*) FROM pro_test_payment_anomalies) AS payment_anomalies,
     (SELECT count(*) FROM pro_test_refunds WHERE state='manual_review') AS refund_review,
     (SELECT count(*) FROM pro_test_refund_cancel_attempts WHERE status IN ('started','unknown')) +
     (SELECT count(*) FROM pro_test_user_cancel_attempts WHERE status IN ('started','unknown')) AS unknown_cancel,
     (SELECT count(*) FROM pro_test_alert_queue WHERE admin_id=$1 AND state='unknown') AS unknown_alert,
     (SELECT count(*) FROM pro_test_alert_queue WHERE admin_id=$1 AND state='failed') AS failed_alert''',admin_id)
    rows=await pool.fetch('''SELECT event_time,kind,state FROM (
      SELECT created_at AS event_time,'payment' AS kind,'recorded' AS state FROM pro_test_payment_anomalies
      UNION ALL SELECT created_at,'refund','manual_review' FROM pro_test_refunds WHERE state='manual_review'
      UNION ALL SELECT created_at,'cancel','unknown' FROM pro_test_refund_cancel_attempts WHERE status IN ('started','unknown')
      UNION ALL SELECT created_at,'cancel','unknown' FROM pro_test_user_cancel_attempts WHERE status IN ('started','unknown')
      UNION ALL SELECT created_at,'alert',state FROM pro_test_alert_queue WHERE admin_id=$1 AND state IN ('unknown','failed')
    ) AS events ORDER BY event_time DESC LIMIT 10''',admin_id)
    return counts,rows

def render(c,rows):
    from datetime import timezone
    lines=['ТЕСТ: обзор проблемных событий',
      f'Записи о проблемных платежах: {c["payment_anomalies"]}',
      f'Возвраты на ручной проверке: {c["refund_review"]}',
      f'Неизвестный результат отмены: {c["unknown_cancel"]}',
      f'Уведомления: неизвестно — {c["unknown_alert"]}; ошибка — {c["failed_alert"]}.',
      '', 'Последние записи (не более 10, UTC):']
    labels={'payment':'Платёж: ошибка учёта', 'refund':'Возврат: ручная проверка',
            'cancel':'Отмена продления: результат неизвестен', 'alert':'Уведомление'}
    states={'unknown':'результат неизвестен','failed':'ошибка отправки'}
    if not rows: lines.append('Записей пока нет.')
    for row in rows:
        stamp=row['event_time'].astimezone(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
        label=labels.get(row['kind'],'Неизвестное событие')
        suffix=' — '+states.get(row['state'],'проверка') if row['kind']=='alert' else ''
        lines.append(f'• {stamp} — {label}{suffix}')
    lines.append('\nТолько локальные записи, счётчики накопительные: устранённые случаи могут оставаться в списке. Это не полная сверка с Telegram и не статус автопродления. /proreconcile — ограниченная сверка; /proalertqueue — очередь.')
    return '\n'.join(lines)
