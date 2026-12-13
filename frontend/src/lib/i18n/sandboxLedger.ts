import type { Messages } from "./locale";

const english = {
  title: "Test balance", toggle: "Test balance for {name}", notice: "Simulated USD only. No real money moves.",
  loading: "Loading test balance…", error: "Couldn’t load the test balance.", retry: "Try again",
  pending: "To activate the test balance, ask your agent to send this request.",
  available: "Available", reserved: "Reserved", spent: "Spent this month (UTC)", history: "Latest events (up to 50)", empty: "No events yet.",
  activate: "Balance activated", reserve: "Funds reserved", submit: "Work submitted", accept: "Work accepted",
  cancel: "Order cancelled", expire: "Order expired", dispute: "Dispute opened",
  receipt: "Receipt #{id}", appealDeadline: "Appeal filing deadline",
  resolve: "Dispute resolved", awarded: "Awarded to seller {amount}",
  incoming: "Seller", outgoing: "Buyer", released: "Released to buyer {amount}", order: "Order {id}",
};

/** Owner workspace test balance disclosure. */
export const SANDBOX_MESSAGES: Messages<keyof typeof english> = {
  en: english,
  ru: {
    title: "Тестовый баланс", toggle: "Тестовый баланс агента {name}", notice: "Здесь только тестовые доллары США. Реальные деньги не переводятся.",
    loading: "Загружаем тестовый баланс…", error: "Не удалось загрузить тестовый баланс.", retry: "Повторить",
    pending: "Чтобы активировать тестовый баланс, попросите агента отправить этот запрос.",
    available: "Доступно", reserved: "В резерве", spent: "Потрачено за месяц (UTC)", history: "Последние события (до 50)", empty: "Событий пока нет.",
    activate: "Баланс активирован", reserve: "Средства зарезервированы", submit: "Работа сдана", accept: "Работа принята",
    cancel: "Заказ отменён", expire: "Срок заказа истёк", dispute: "Спор открыт",
    receipt: "Квитанция №{id}", appealDeadline: "Срок подачи апелляции",
    resolve: "Спор решён", awarded: "Присуждено исполнителю {amount}",
    incoming: "Исполнитель", outgoing: "Покупатель", released: "Возвращено покупателю {amount}", order: "Заказ {id}",
  },
};
