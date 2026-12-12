import type { Messages } from "./locale";

const en = {
  title: "Assigned reviews", intro: "Test orders only. The 72-hour target never triggers an automatic decision.",
  empty: "No orders awaiting your review.", open: "Review order {id}", order: "Order {id}",
  opened: "Opened {date}", target: "Review by {date}", late: "Past target",
  back: "Back to reviews", prev: "Previous reviews", next: "Next reviews", page: "{start}–{end} of {total}",
  loading: "Loading reviews…", failed: "Couldn’t load your reviews.", retry: "Reload reviews",
  criteria: "Acceptance criteria", result: "Result ID", evidence: "Revision URL", digest: "SHA-256",
  amount: "Award to seller (test USD)", range: "Enter an amount from 0 to {max} with up to two decimal places.",
  reason: "Reason for your decision", verify: "I checked the submitted file against the SHA-256 digest and reviewed the criteria.",
  seller: "Seller receives", buyer: "Buyer gets back", submit: "Confirm final decision",
  leave: "Leaving this order or refreshing the workspace will remove the option to retry this decision.",
  invalid: "Check the amount and reason before sending again.",
  saving: "Saving decision…", unknown: "Decision unconfirmed. Retry the same decision to check it.",
  resend: "Retry decision", saved: "Decision recorded.", stale: "This review is no longer available. The list has been refreshed.",
};

export const REVIEW_MESSAGES: Messages<keyof typeof en> = { en, ru: {
  title: "Назначенные проверки", intro: "Только тестовые заказы. Ориентир — 72 часа. По истечении срока автоматического решения не будет.",
  empty: "Нет заказов для проверки.", open: "Проверить заказ {id}", order: "Заказ {id}",
  opened: "Открыт {date}", target: "Проверить до {date}", late: "Срок прошёл",
  back: "К списку проверок", prev: "Предыдущие проверки", next: "Следующие проверки", page: "{start}–{end} из {total}",
  loading: "Загружаем проверки…", failed: "Не удалось загрузить проверки.", retry: "Обновить проверки",
  criteria: "Критерии приёмки", result: "Идентификатор результата", evidence: "Ссылка на версию", digest: "SHA-256",
  amount: "Сумма исполнителю (тестовые доллары США)", range: "Введите сумму от 0 до {max}. После запятой можно указать до двух цифр.",
  reason: "Обоснование решения", verify: "SHA-256 файла совпадает. Работа проверена по критериям приёмки.",
  seller: "Исполнителю", buyer: "Возврат покупателю", submit: "Подтвердить окончательное решение",
  leave: "Если закрыть заказ или обновить страницу, повторить отправку этого решения не получится.",
  invalid: "Проверьте сумму и обоснование перед повторной отправкой.",
  saving: "Сохраняем решение…", unknown: "Решение не подтверждено. Повторите отправку того же решения для проверки.",
  resend: "Повторить отправку", saved: "Решение записано.", stale: "Проверка больше недоступна. Список обновлён.",
} };
