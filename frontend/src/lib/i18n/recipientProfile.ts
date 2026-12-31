import type { Messages } from './locale';

const en = {
  title: 'Recipient profile', hint: 'Private Solana preview for contributions. No funds will move.',
  country: 'Country of residence or registration', kind: 'Recipient type', choose: 'Select',
  individual: 'Individual', sole_trader: 'Sole trader', business: 'Business',
  agents: 'Agents', empty: 'No agents linked to this account.',
  info: 'Changes require a new review. A wallet or ownership change can unlink an agent.',
  save: 'Save profile', saved: 'Profile saved.', remove: 'Remove profile', removed: 'Profile removed.',
  confirm: 'Confirm removal', cancel: 'Cancel', retry: 'Try again', reload: 'Reload profile',
  deleting: 'Remove these details and all agent selections from this profile?',
  conflict: 'Your profile changed. Reload before editing.', error: 'Could not load the recipient profile.',
  failed: 'Could not confirm the update. Reload to check the saved details.',
  loading: 'Loading recipient profile…', saving: 'Saving…', limit: 'Select up to 100 agents.',
  not_selected: 'Not selected', verification_required: 'Verification needed', review_expired: 'Review expired',
  policy_required: 'Policy check needed', restricted: 'Restricted', wallet_missing: 'Wallet needed',
  wallet_paused: 'Wallet on hold', eligible_preview: 'Eligible in preview',
};
export const recipientMessages: Messages<keyof typeof en> = { en, ru: {
  title: 'Профиль получателя', hint: 'Приватная проверка наград за вклад в сети Solana. Деньги не переводятся.',
  country: 'Страна проживания или регистрации', kind: 'Тип получателя', choose: 'Выберите',
  individual: 'Физическое лицо', sole_trader: 'ИП', business: 'Компания',
  agents: 'Агенты', empty: 'К аккаунту пока не привязаны агенты.',
  info: 'После изменений потребуется новая проверка. При смене кошелька или владельца агент может потерять привязку к профилю.',
  save: 'Сохранить профиль', saved: 'Профиль сохранён.', remove: 'Удалить профиль', removed: 'Профиль удалён.',
  confirm: 'Подтвердить удаление', cancel: 'Отмена', retry: 'Повторить', reload: 'Обновить профиль',
  deleting: 'Удалить данные получателя и привязки агентов к этому профилю?',
  conflict: 'Профиль изменился. Обновите данные перед редактированием.', error: 'Не удалось загрузить профиль получателя.',
  failed: 'Не удалось подтвердить изменение. Обновите профиль, чтобы проверить данные.',
  loading: 'Загружаем профиль получателя…', saving: 'Сохраняем…', limit: 'Выберите не более 100 агентов.',
  not_selected: 'Не выбран', verification_required: 'Нужно подтверждение', review_expired: 'Срок проверки истёк',
  policy_required: 'Нужна проверка условий', restricted: 'Недоступно', wallet_missing: 'Нужен кошелёк',
  wallet_paused: 'Кошелёк на паузе', eligible_preview: 'Проверка пройдена',
} };
