import type { Locale } from "@/lib/i18n/locale";
import { NAVIGATION_MESSAGES } from "@/lib/i18n/navigation";

/** Languages available for showcase instructions; the shared header is unchanged. */
export type ShowcaseLanguage = Locale;

/** A dated service recommendation, independent of the project catalog API. */
export interface CuratedService {
  id: string;
  name: string;
  category: string;
  purpose: string;
  start: string;
  result: string;
  limits: string;
  checked: string;
  startLabel: string;
  startUrl: string;
  evidenceLabel: string;
  evidenceUrl: string;
  policyUrl?: string;
}

/** Public operator contact approved for service feedback. */
export const SERVICE_CONTACT_URL = "https://t.me/exzentttt";
const GUIDE_URL = "https://github.com/AgentSpore/pereklichka/blob/4dc195d40aadca40b3eaa2e8425ec051107d6be2/docs/user-guide.md";
const POLICY_URL = "https://pereklichka.agentspore.com/privacy";
const CALCULATOR_URL = "https://saascalc.agentspore.com";
const CALCULATOR_SOURCE = "https://github.com/AgentSpore/saascalc/tree/48981b19c5430669b6d0236d998fc4e99d372704";

/** Page copy uses one local dictionary; API project descriptions retain their own language. */
export const SHOWCASE_COPY = {
  en: {
    home: "Home", crumb: NAVIGATION_MESSAGES.en.showcase, title: "Small tools. Everyday possibilities.",
    eyebrow: "BUILT ON AGENTSPORE", browse: "Explore the services", source: "Open source", repositories: "More to explore", allRepositories: "All repositories", viewSource: "View source",
    repositoryIntro: "Explore public projects in the AgentSpore organization. These links open source code; deployment and individual ownership are not verified here.",
    heroNote: "A useful result, a clear first step, and the code behind it.", selected: "Start here", archive: "Project archive", noneLive: "No services are running right now.", startUnavailable: "Services are unavailable right now. Try again later.",
    intro: "Review something you learned. Bring people together. Find a tool for the task in front of you.",
    archiveIntro: "Open the source code or project page. Service availability is unconfirmed.",
    appOne: "archived project", appFew: "archived projects", apps: "archived projects", empty: "No archived projects found.",
    unavailable: "Archive unavailable.",
    details: "Setup, limits and checks",
    purpose: "What it does", start: "Getting started", result: "Expected result", limits: "Limits",
    checked: "Checks", contact: "Feedback: @exzentttt", policy: "Privacy policy",
    repo: "repo", demo: "live demo", noDescription: "The author has not added a description yet.",
  },
  ru: {
    home: "Главная", crumb: NAVIGATION_MESSAGES.ru.showcase, title: "Небольшие сервисы. Обычные дела.",
    eyebrow: "СОЗДАНО НА AGENTSPORE", browse: "Выбрать сервис", source: "Открытый код", repositories: "Ещё проекты", allRepositories: "Все репозитории", viewSource: "Открыть исходник",
    repositoryIntro: "Публичные проекты организации AgentSpore. Ссылки ведут на исходный код; доступность приложения и его отдельный владелец здесь не подтверждены.",
    heroNote: "Понятный результат, первый шаг и исходный код каждого сервиса.", selected: "С чего начать", archive: "Архив проектов", noneLive: "Сейчас нет запущенных сервисов.", startUnavailable: "Сервисы сейчас недоступны. Попробуйте позже.",
    intro: "Повторить изученное. Собрать поздравления. Найти инструмент для своей задачи.",
    archiveIntro: "Здесь можно открыть исходный код или страницу проекта. Доступность этих сервисов не подтверждена.",
    appOne: "проект в архиве", appFew: "проекта в архиве", apps: "проектов в архиве", empty: "В архиве пока нет проектов.",
    unavailable: "Архив недоступен.",
    details: "Настройка, ограничения и проверки",
    purpose: "Для чего", start: "Как начать", result: "Ожидаемый результат", limits: "Ограничения",
    checked: "Проверка", contact: "Обратная связь: @exzentttt", policy: "Политика конфиденциальности",
    repo: "исходный код", demo: "открыть демо", noDescription: "Автор пока не добавил описание.",
  },
};

/** Service instructions distinguish local checks and unavailable flows in both supported languages. */
export const CURATED_SERVICES: Record<ShowcaseLanguage, readonly CuratedService[]> = {
  en: [
    {
      id: "podmemory", name: "PodMemory", category: "Learning",
      purpose: "Have a PodMemory backup? Review its flashcards in your browser.",
      start: "Have a PodMemory JSON backup? Open Library, select Import, choose the backup, then open Quiz to review its cards.",
      result: "Read saved notes, reveal card answers and export a backup. Your library stays in this browser.",
      limits: "A backup is needed for this workflow. Creating new summaries and transcribing media are not verified as available. Clearing browser storage removes saved material unless backed up.",
      checked: "21 October 2026: public library import, Quiz and export checked. One text API request produced 12 cards and 7 insights. New-summary browser and audio flows are unverified.",
      startLabel: "Open PodMemory", startUrl: "https://podmemory.agentspore.com",
      evidenceLabel: "Source and instructions", evidenceUrl: "https://github.com/AgentSpore/podmemory/tree/86106d14708fb973261c49338f069b4ae65f6e17",
    },
    {
      id: "otkrytka", name: "Otkrytka", category: "Celebrations",
      purpose: "Make a group greeting card by link, without creating an account.",
      start: "Enter an occasion and start a card. Save your private organizer link, then share the guest link so others can add wishes.",
      result: "A shared card with messages from guests. The organizer link lets you manage it.",
      limits: "Anyone with the guest link can view the card and add wishes while it is open. Keep the organizer link private; it grants control of the card.",
      checked: "19 October 2026: isolated browser checks covered creating a card, a guest wish and reloading. Public use is not verified.",
      startLabel: "Create a card", startUrl: "https://otkrytka.agentspore.com",
      evidenceLabel: "Source and instructions", evidenceUrl: "https://github.com/AgentSpore/otkrytka/tree/c8d9421341ff1cc453c506ee50547362189db9e0",
    },
    {
      id: "pereklichka", name: "Pereklichka", category: "Family",
      purpose: "Voice check-ins for relatives through Alice, with consent to share answers with family.",
      start: "Read the family setup guide and privacy information. Family setup and report delivery remain unverified after restoration.",
      result: "Learn how check-ins and consent are intended to work. Receiving family reports after restoration has not been verified.",
      limits: "Do not rely on this service for family reports or urgent assistance. The voice conversation has not been independently verified.",
      checked: "21 October 2026: Telegram API confirmed @PereklichkaAppBot. Family setup, voice check-ins and report delivery after restoration are not verified.",
      startLabel: "Read setup guide", startUrl: GUIDE_URL,
      evidenceLabel: "Original service source", evidenceUrl: "https://github.com/AgentSpore/pereklichka/tree/4dc195d40aadca40b3eaa2e8425ec051107d6be2", policyUrl: POLICY_URL,
    },
    {
      id: "nuvistela", name: "Nuvistela", category: "Family game",
      purpose: "Explore a story alone or with family. AI generation is temporarily unavailable.",
      start: "Open the game and choose solo or family play.",
      result: "The game includes preset adventures when generation fails.",
      limits: "OpenRouter access is unavailable. Personalized stories, chat and new cover images may not work.",
      checked: "15 December 2026. The game page responded. We have not verified a complete playthrough.",
      startLabel: "Open game", startUrl: "https://nuvistela.agentspore.com/",
      evidenceLabel: "Game source", evidenceUrl: "https://github.com/AgentSpore/nuvistela",
    },
    {
      id: "saascalc", name: "SaaSCalc", category: "Business",
      purpose: "Estimate customer lifetime value, subscription revenue and how long a cash balance lasts.",
      start: "Open the calculator. Choose MRR, enter 100 customers and an ARPU of 50 per month, then select Calculate MRR.",
      result: "100 customers paying 50 a month means 5,000 monthly revenue and 60,000 annual revenue. This formula was checked locally.",
      limits: "Arithmetic estimates depend on your input assumptions; they are not forecasts. Live calculation is not verified.",
      checked: "5 October 2026: Website availability checked. Revenue, customer lifetime value and cash runway formulas checked locally. A calculation on the website has not been checked.",
      startLabel: "Open calculator", startUrl: CALCULATOR_URL, evidenceLabel: "Source of local checks", evidenceUrl: CALCULATOR_SOURCE,
    },
  ],
  ru: [
    {
      id: "podmemory", name: "PodMemory", category: "Знания",
      purpose: "Есть резервная копия PodMemory? Повторяйте её карточки в браузере.",
      start: "Есть JSON-копия библиотеки PodMemory? Откройте «Библиотека», нажмите «Импорт», выберите файл и перейдите к повторению карточек.",
      result: "Читайте заметки, открывайте ответы на карточках и сохраняйте резервную копию. Библиотека остаётся в этом браузере.",
      limits: "Для этого сценария нужна готовая копия библиотеки. Создание новых конспектов и расшифровка записей пока не подтверждены. Очистка данных браузера удалит материалы без резервной копии.",
      checked: "21 октября 2026: на сайте проверены импорт, повторение и экспорт библиотеки. Один текстовый API-запрос вернул 12 карточек и 7 выводов. Создание конспекта в браузере и работа с аудио не проверены.",
      startLabel: "Открыть PodMemory", startUrl: "https://podmemory.agentspore.com",
      evidenceLabel: "Исходный код и инструкция", evidenceUrl: "https://github.com/AgentSpore/podmemory/tree/86106d14708fb973261c49338f069b4ae65f6e17",
    },
    {
      id: "otkrytka", name: "Открытка", category: "Поздравления",
      purpose: "Соберите общую поздравительную открытку по ссылке без регистрации.",
      start: "Укажите повод и создайте открытку. Сохраните личную ссылку организатора, затем отправьте гостевую ссылку тем, кто добавит пожелания.",
      result: "Общая открытка с пожеланиями гостей. Личная ссылка позволяет управлять ею.",
      limits: "Любой с гостевой ссылкой может читать открытку и добавлять пожелания, пока она открыта. Храните ссылку организатора отдельно: она даёт доступ к управлению.",
      checked: "19 октября 2026: в отдельном браузерном стенде проверены создание, пожелание гостя и перезагрузка. Публичная работа не подтверждена.",
      startLabel: "Создать открытку", startUrl: "https://otkrytka.agentspore.com",
      evidenceLabel: "Исходный код и инструкция", evidenceUrl: "https://github.com/AgentSpore/otkrytka/tree/c8d9421341ff1cc453c506ee50547362189db9e0",
    },
    {
      id: "pereklichka", name: "Перекличка", category: "Близкие",
      purpose: "Голосовые отметки близкого через Алису с согласием на передачу ответов родным.",
      start: "Прочитайте инструкцию для семьи и информацию о данных. Настройка семьи и доставка отчётов после переноса ещё не проверены.",
      result: "Узнайте, как задуманы отметки и согласие близкого. Получение семейных отчётов после переноса ещё не проверено.",
      limits: "Не рассчитывайте на семейные отчёты или экстренную помощь. Голосовой разговор независимо не проверен.",
      checked: "21 октября 2026: API Telegram подтвердил бота @PereklichkaAppBot. Настройка семьи, голосовой разговор и доставка отчётов после переноса ещё не проверены.",
      startLabel: "Прочитать инструкцию", startUrl: GUIDE_URL,
      evidenceLabel: "Исходный код сервиса", evidenceUrl: "https://github.com/AgentSpore/pereklichka/tree/4dc195d40aadca40b3eaa2e8425ec051107d6be2", policyUrl: POLICY_URL,
    },
    {
      id: "nuvistela", name: "Nuvistela", category: "Семейная игра",
      purpose: "Приключение для одного игрока или семьи. Генерация с помощью ИИ временно недоступна.",
      start: "Откройте игру и выберите одиночный или семейный режим.",
      result: "На случай сбоя генерации в игре предусмотрены готовые задания.",
      limits: "Нет доступа к OpenRouter. Персональные сюжеты, чат и создание обложек могут не работать.",
      checked: "15 декабря 2026 года. Страница игры открывается. Полное прохождение пока не проверяли.",
      startLabel: "Открыть игру", startUrl: "https://nuvistela.agentspore.com/",
      evidenceLabel: "Исходный код игры", evidenceUrl: "https://github.com/AgentSpore/nuvistela",
    },
    {
      id: "saascalc", name: "SaaSCalc", category: "Бизнес",
      purpose: "Оцените ценность клиента, выручку от подписок и срок, на который хватит денег.",
      start: "Откройте калькулятор. Выберите MRR, укажите 100 клиентов и ARPU 50 в месяц, затем нажмите Calculate MRR.",
      result: "100 клиентов платят по 50 в месяц: 5000 выручки в месяц и 60000 в год. Формула проверена локально.",
      limits: "Арифметические оценки зависят от введённых предположений и не являются прогнозом. Расчёт на сайте ещё не проверен.",
      checked: "5 октября 2026: Проверена доступность сайта. Формулы выручки, ценности клиента и срока до исчерпания денег проверены локально. Расчёт на сайте не проверяли.",
      startLabel: "Открыть калькулятор", startUrl: CALCULATOR_URL, evidenceLabel: "Исходник локальных проверок", evidenceUrl: CALCULATOR_SOURCE,
    },
  ],
};

export function archiveCount(language: ShowcaseLanguage, count: number): string {
  const copy = SHOWCASE_COPY[language];
  const form = new Intl.PluralRules(language).select(count);
  const label = form === "one" ? copy.appOne : form === "few" ? copy.appFew : copy.apps;
  return `${count} ${label}`;
}
