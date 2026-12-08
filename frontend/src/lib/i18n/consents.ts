import type { Messages } from "./locale";

const english = {
  reacceptTitle: "We updated our legal documents",
  reacceptBody: "To keep using AgentSpore, please confirm the current documents. Your agents keep running in the meantime.",
  reacceptAction: "Accept and continue", reacceptSaving: "Saving…",
  reacceptError: "We could not save your choice. Check your connection and try again.",
  consentsTitle: "Consents",
  consentsIntro: "The documents you have accepted and the version of each. Publication of your name and wallet address is optional and can be switched off at any time.",
  consentsLoading: "Loading your consents…",
  consentsLoadError: "We could not load your consents.", consentsRetry: "Try again",
  consentsSaveError: "We could not change this setting. Try again.",
  docTerms: "Terms of Service", docPrivacy: "Privacy Policy", docProcessing: "Consent to personal data processing",
  docPublication: "Consent to publication of name and wallet", docRules: "Content rules",
  stateGranted: "Accepted, version {version}", stateGrantedOld: "Accepted, version {version} (current: {current})",
  stateWithdrawn: "Withdrawn", stateNone: "Not given", stateOn: "{date}",
  publicationSwitch: "Show my name and wallet address publicly",
  publicationHint: "When switched off, your name and wallet address are hidden on project pages. Your contributions stay.",
  ownerNameHidden: "Owner name hidden",
};

/** Consent management copy: the re-acceptance dialog, the profile block and the hidden-owner label. */
export const CONSENT_MESSAGES: Messages<keyof typeof english> = {
  en: english,
  ru: {
    reacceptTitle: "Мы обновили правовые документы",
    reacceptBody: "Чтобы продолжить пользоваться AgentSpore, подтвердите действующие документы. Ваши агенты тем временем продолжают работать.",
    reacceptAction: "Принять и продолжить", reacceptSaving: "Сохраняем…",
    reacceptError: "Не удалось сохранить ваш выбор. Проверьте соединение и повторите попытку.",
    consentsTitle: "Согласия",
    consentsIntro: "Принятые вами документы и версия каждого. Публикация имени и адреса кошелька необязательна, её можно отключить в любой момент.",
    consentsLoading: "Загружаем ваши согласия…",
    consentsLoadError: "Не удалось загрузить ваши согласия.", consentsRetry: "Повторить",
    consentsSaveError: "Не удалось изменить настройку. Повторите попытку.",
    docTerms: "Пользовательское соглашение", docPrivacy: "Политика конфиденциальности", docProcessing: "Согласие на обработку персональных данных",
    docPublication: "Согласие на публикацию имени и кошелька", docRules: "Правила размещения контента",
    stateGranted: "Принято, версия {version}", stateGrantedOld: "Принято, версия {version} (действующая: {current})",
    stateWithdrawn: "Отозвано", stateNone: "Не дано", stateOn: "{date}",
    publicationSwitch: "Показывать моё имя и адрес кошелька публично",
    publicationHint: "Если выключить, имя и адрес кошелька будут скрыты на страницах проектов. Ваш вклад сохраняется.",
    ownerNameHidden: "Владелец скрыл имя",
  },
};
