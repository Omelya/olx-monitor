"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { DEFAULT_LIST_VIEW, type ListView } from "@/lib/listings/view";
import { saveListViewAction } from "@/lib/listings/view-actions";

interface ListViewState {
  /** Вигляд, у якому просто зараз малюється список. */
  view: ListView;
  /** Обрати вигляд. Перемальовує одразу, запис у профіль їде слідом. */
  select: (next: ListView) => void;
}

const ListViewContext = createContext<ListViewState | null>(null);

/**
 * Спільний вигляд списку для перемикача й самої стрічки.
 *
 * ⚠️ **Це головна причина існування файлу.** Раніше перемикач тримав вибір у
 * власному `useOptimistic`, а стрічка малювалася з серверного пропса. Джерел
 * правди виходило два, і збігалися вони лише тоді, коли серверний
 * ререндер після `revalidatePath` встигав приїхати до кінця переходу. На
 * третьому-п'ятому швидкому перемиканні не встигав: запит у бекенд ішов, а
 * список лишався в старому вигляді (оптимістичне значення React уже скинув,
 * а новий пропс ще не приїхав). Тепер значення рівно одне, живе в клієнті, і
 * від гонки з ревалідацією не залежить взагалі.
 *
 * Стан навмисно звичайний `useState`, а не `useOptimistic`: вигляд списку —
 * не «оптимістичне» відображення серверного стану, яке треба відкотити, щойно
 * перехід завершився. Це вибір людини, і він має триматися на екрані рівно
 * доти, доки вона не обере інший або доки бекенд не скаже, що записати не
 * вдалося.
 */
export function ListViewProvider({
  initialView = DEFAULT_LIST_VIEW,
  children,
}: {
  /** Вигляд із профілю: перший кадр уже правильний, без блимання. */
  initialView?: ListView;
  children: ReactNode;
}) {
  const [view, setView] = useState(initialView);

  // Профіль лишається джерелом правди між відкриттями сторінки: якщо вигляд
  // змінили деінде (інша вкладка, інший пристрій) і серверний рендер приїхав з
  // новим значенням — приймаємо його. Але тільки коли воно справді змінилося,
  // інакше цей же ефект затирав би щойно зроблений вибір старим пропсом на
  // кожному ререндері сторінки.
  const knownServerView = useRef(initialView);
  useEffect(() => {
    if (knownServerView.current !== initialView) {
      knownServerView.current = initialView;
      setView(initialView);
    }
  }, [initialView]);

  // Який вибір поїхав у бекенд останнім. Відповіді на паралельні записи
  // приходять у довільному порядку, тож відкочувати вигляд має право лише
  // невдача найсвіжішого з них — інакше протухла відповідь на передостанній
  // клік смикала б список назад.
  const latestRequest = useRef(0);

  // Що показуємо просто зараз — у ref теж, щоб `select` міг відсіяти клік по
  // вже обраному вигляду, не перечитуючи стан і не перестворюючись на кожну
  // зміну. Побічну дію (запит) навмисно тримаємо **поза** оновлювачем стану:
  // у StrictMode React викликає оновлювачі двічі, і запит пішов би теж двічі.
  const viewRef = useRef(view);
  viewRef.current = view;

  const select = useCallback((next: ListView) => {
    if (viewRef.current === next) {
      return;
    }
    viewRef.current = next;
    setView(next);

    const ticket = ++latestRequest.current;
    // Запис у профіль свідомо не блокує перемикач і не показує помилки:
    // вигляд списку не варт того, щоб перебивати людині роботу тостом.
    void saveListViewAction(next).then((result) => {
      if (!result.ok && ticket === latestRequest.current) {
        viewRef.current = knownServerView.current;
        setView(knownServerView.current);
      }
    });
  }, []);

  return <ListViewContext.Provider value={{ view, select }}>{children}</ListViewContext.Provider>;
}

/**
 * Поточний вигляд списку.
 *
 * Поза провайдером кидає: мовчазний дефолт означав би, що перемикач і стрічка
 * знову розійшлися — рівно та поломка, заради якої з'явився цей контекст.
 */
export function useListView(): ListViewState {
  const state = useContext(ListViewContext);
  if (state === null) {
    throw new Error("useListView треба викликати всередині <ListViewProvider>");
  }
  return state;
}
