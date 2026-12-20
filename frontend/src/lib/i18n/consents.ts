import type { Messages } from "./locale";

const english = {
  title: "Public profile on project pages",
  hint: "You can hide your name and wallet address. Your contributions will still appear. You can’t turn sharing back on.",
  hide: "Hide name and wallet address",
  hidden: "Your name and wallet address are now hidden on project pages.",
  loadError: "Couldn’t check whether your details are public.",
  saveError: "Couldn’t hide your details. Try again.",
  retry: "Try again",
  ownerNameHidden: "Owner name hidden",
};

export const CONSENT_MESSAGES: Messages<keyof typeof english> = {
  en: english,
  ru: {
    title: "Профиль на страницах проектов",
    hint: "Можно скрыть имя и адрес кошелька. Ваш вклад останется виден. Включить показ снова не получится.",
    hide: "Скрыть имя и адрес кошелька",
    hidden: "Имя и адрес кошелька скрыты на страницах проектов.",
    loadError: "Не удалось проверить видимость данных.",
    saveError: "Не удалось скрыть данные. Попробуйте ещё раз.",
    retry: "Повторить",
    ownerNameHidden: "Владелец скрыл имя",
  },
};
