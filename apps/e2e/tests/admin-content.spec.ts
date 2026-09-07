import { createAccount, createFilter } from "../src/backend";
import { seedFilterListing } from "../src/db";
import { expect, test } from "../src/fixtures";
import { serverAction } from "../src/ui";

/**
 * Перегляд чужого вмісту — єдина дія адмінки, яка віддає особисті дані людини.
 *
 * 🔴 **Головне твердження файлу — ланцюг «причина → вміст → рядок у журналі»
 * цілий від браузера до Postgres.** Кожну ланку окремо вже перевіряють інші:
 * pytest — правила бекенда, `node --test` — видимість кнопки за роллю. Ніщо з
 * цього не доводить, що причина, набрана в діалозі, доїхала до колонки
 * `admin_audit_log.reason` **тим самим текстом** — а саме за нею колись і
 * шукатимуть, навіщо хтось дивився чужі запити.
 *
 * 🔴 **Модератор перевіряється окремою фікстурою, а не прапорцем.** Розкладка
 * прав приїжджає з `readMe()`, тобто з бекенда, тож підмінити роль на клієнті
 * означало б перевірити власну підміну.
 *
 * ⚠️ **`serverAction()` створюється ДО кліку.** Показ вмісту — Server Action,
 * і `goto('/admin/audit')`, поданий до того, як він завершився, прочитав би
 * журнал раніше, ніж у нього ляже рядок: тест упав би пізніше й в іншому
 * місці, ніж зламався.
 */

/** Те, що «шукає» жертва. Рядок упізнаваний: його шукають на екрані. */
const SECRET_QUERY = "e2e-таємний-запит";
const REASON = "Скарга на шахрайство, e2e-перевірка";

test.describe("Адмінка: перегляд вмісту акаунта", () => {
  test("🔴 суперадмін бачить вміст після причини, і причина лягає в журнал", async ({
    signedInAdmin: page,
    adminAccount,
  }) => {
    const target = await createAccount("content-view");
    const filter = await createFilter(target, "Таємний фільтр", { query: SECRET_QUERY });
    await seedFilterListing({ filterId: filter.id, title: "Знахідка e2e", price: 4200 });

    await page.goto(`/admin/users/${target.id}`);
    await expect(page).toHaveURL(new RegExp(`/admin/users/${target.id}$`));

    // 🔴 До підтвердження вмісту на екрані немає. Це і є сенс окремої дії:
    // відкриття картки не є переглядом чужих даних.
    await expect(page.getByText(SECRET_QUERY)).toHaveCount(0);

    await page.getByRole("button", { name: "Подивитися вміст" }).click();

    const dialog = page.getByRole("alertdialog");
    // Без причини кнопку натиснути не можна — і людині сказано, що саме буде
    // записано, **поки вона ще може передумати**.
    const confirm = dialog.getByRole("button", { name: "Подивитися вміст" });
    await expect(confirm).toBeDisabled();
    await expect(dialog.getByText(/буде записаний у журнал/)).toBeVisible();

    await dialog.getByLabel("Причина").fill(REASON);
    await expect(confirm).toBeEnabled();

    const done = serverAction(page);
    await confirm.click();
    await done;

    // Вміст на екрані: і назва фільтра, і сам пошуковий запит.
    await expect(page.getByText("Таємний фільтр")).toBeVisible();
    await expect(page.getByText(SECRET_QUERY)).toBeVisible();
    await expect(page.getByRole("link", { name: "Знахідка e2e" })).toBeVisible();

    // 🔴 І рядок у журналі — з тією самою причиною, слово в слово.
    await page.goto("/admin/audit");
    await expect(page).toHaveURL(/\/admin\/audit$/);

    // ⚠️ Пошта звіряється **всередині рядка журналу**, а не по всій сторінці:
    // у шапці висить прихований адаптивний `<span>` з тією самою поштою, і
    // `getByText(...).first()` знайшов би саме його — тобто тест проходив би
    // навіть із порожнім журналом.
    const row = page.locator("li", { hasText: REASON }).first();
    await expect(row).toBeVisible();
    await expect(row).toContainText(adminAccount.email);
    await expect(row).toContainText(target.email);
  });

  test("модератор не бачить ні кнопки вмісту, ні полиці з роллю", async ({
    signedInModerator: page,
    moderatorAccount,
  }) => {
    const target = await createAccount("content-moder");
    await createFilter(target, "Чужий фільтр", { query: SECRET_QUERY });

    await page.goto(`/admin/users/${target.id}`);
    await expect(page).toHaveURL(new RegExp(`/admin/users/${target.id}$`));

    // Модератор сюди доходить — розділ для нього відкритий, і це важливо:
    // якби він упирався в гейт, відсутність кнопок нічого не доводила б.
    expect(moderatorAccount.role).toBe("moderator");
    await expect(page.getByRole("heading", { name: target.email })).toBeVisible();
    await expect(page.getByRole("button", { name: "Заблокувати" })).toBeVisible();

    // 🔴 Кнопок немає **взагалі**, а не заблокованими: `toHaveCount(0)`, а не
    // `toBeDisabled()`. Сіра кнопка обіцяла б дію, якої в цієї ролі немає.
    await expect(page.getByRole("button", { name: "Подивитися вміст" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Змінити полицю" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Змінити роль" })).toHaveCount(0);

    // І самого вмісту теж немає — ні кнопки, ні того, що вона показує.
    await expect(page.getByText(SECRET_QUERY)).toHaveCount(0);
    await expect(page.getByText("Вміст акаунта")).toHaveCount(0);
  });

  test("блокування з причиною лишає рядок у журналі", async ({ signedInAdmin: page }) => {
    const target = await createAccount("content-block");
    const reason = "Порушення правил, e2e-блокування";

    await page.goto(`/admin/users/${target.id}`);
    await expect(page).toHaveURL(new RegExp(`/admin/users/${target.id}$`));

    await page.getByRole("button", { name: "Заблокувати" }).click();
    const dialog = page.getByRole("alertdialog");
    await dialog.getByLabel("Причина").fill(reason);

    const done = serverAction(page);
    await dialog.getByRole("button", { name: "Заблокувати" }).click();
    await done;

    // Стан акаунта змінився на самій картці…
    await expect(page.getByRole("button", { name: "Розблокувати" })).toBeVisible();

    // …і про це є рядок у журналі — з причиною, яку набрали в діалозі.
    await page.goto("/admin/audit");
    await expect(page).toHaveURL(/\/admin\/audit$/);
    await expect(page.getByText(reason).first()).toBeVisible();
  });
});
