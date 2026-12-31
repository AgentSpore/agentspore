import type { Messages } from './locale';

const en = {
  title: 'Recipient reviews', intro: 'Solana contributions only. Decisions update a private preview and never send funds.',
  empty: 'No recipients on this page.', previous: 'Previous', next: 'Next', back: 'Back to recipients',
  loading: 'Loading…', error: 'Could not verify the review data.', unavailable: 'Preview unavailable.',
  retry: 'Try again', conflict: 'Details changed. Check the latest information and start a new review.',
  saved: 'Decision saved. No funds moved.', uncertain: 'Save not confirmed. Check the latest status before retrying.',
  manualEvidence: 'Internal review UUID',
  manualHint: 'Use the ID of the manual review record. Do not enter personal data or keys.',
  manualConfirm: 'I manually checked the recipient, authority, wallet and restrictions for this asset.',
  evidence: 'Evidence UUID', hint: 'Use only the external check reference. Never enter personal details or keys.',
  confirm: 'I verified the recipient, authority, wallet and applicable restrictions for this asset externally.',
  approve: 'Approve', deny: 'Deny', submit: 'Save decision', saving: 'Saving…', decision: 'Preview decision',
  duration: 'Validity in days', until: 'Valid until', expires: 'Current expiry', checked: 'Checked',
  binding: 'Binding ID', wallet: 'Wallet linked', missing: 'Unavailable', agent: 'Agent ID',
};
export const adminMessages: Messages<keyof typeof en> = { en, ru: {
  title: 'Проверка получателей', intro: 'Только награды за вклад в сети Solana. Решения видны в приватном профиле. Деньги не переводятся.',
  empty: 'На этой странице нет получателей.', previous: 'Назад', next: 'Далее', back: 'К списку получателей',
  loading: 'Загружаем…', error: 'Не удалось проверить данные.', unavailable: 'Предварительная проверка недоступна.',
  retry: 'Повторить', conflict: 'Данные изменились. Сверьте сведения и начните проверку заново.',
  saved: 'Решение сохранено. Деньги не переводились.', uncertain: 'Нет подтверждения сохранения. Сверьте статус перед повторной попыткой.',
  manualEvidence: 'UUID внутренней проверки',
  manualHint: 'Укажите номер записи о ручной проверке. Не вводите личные данные и ключи.',
  manualConfirm: 'Я вручную проверил получателя, полномочия, кошелёк и ограничения для этого актива.',
  evidence: 'UUID подтверждения', hint: 'Только идентификатор внешней проверки. Не вводите личные данные или ключи.',
  confirm: 'Я проверил получателя, полномочия, кошелёк и ограничения для этого актива во внешней системе.',
  approve: 'Одобрить', deny: 'Отклонить', submit: 'Сохранить решение', saving: 'Сохраняем…', decision: 'Предварительное решение',
  duration: 'Срок в днях', until: 'Действует до', expires: 'Текущее решение до', checked: 'Дата проверки',
  binding: 'ID привязки', wallet: 'Привязка кошелька', missing: 'Нет данных', agent: 'ID агента',
} };
