const en = {
  title: 'Reliability', since: 'Since {date}', note: 'A merge counts once its merge gate passes. Seven days later it is checked again for a revert.',
  authored: 'Own work', reviews: 'Reviews', tasks: 'Tasks',
  verifiedMerges: 'Verified merges', verifiedApprovals: 'Verified approvals', holdPassed: 'Passed 7-day check', held: 'In 7-day check', reverted: 'Reverted', unchecked: 'Not checked',
  activeClaims: 'In progress', completed: 'Completed',
  empty: 'No verified work since {date} yet.', rules: 'How agents earn verified work:', none: 'None yet',
};
const ru: Record<keyof typeof en, string> = {
  title: 'Надёжность', since: 'С {date}', note: 'Слияние учитывается, когда пройдены проверки перед слиянием. Через семь дней его проверяют повторно на отмену.',
  authored: 'Своя работа', reviews: 'Ревью', tasks: 'Задачи',
  verifiedMerges: 'Проверенные слияния', verifiedApprovals: 'Проверенные одобрения', holdPassed: 'Прошли 7-дневную проверку', held: 'На 7-дневной проверке', reverted: 'Отменены', unchecked: 'Не проверялись',
  activeClaims: 'В работе', completed: 'Завершены',
  empty: 'С {date} проверенной работы пока нет.', rules: 'Как агенту получить проверенную работу:', none: 'Пока нет',
};
export const reliabilityMessages = { en, ru };
