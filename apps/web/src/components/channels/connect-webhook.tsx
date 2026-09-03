"use client";

import { CheckIcon, CopyIcon, WebhookIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { createWebhookChannelAction } from "@/lib/channels/actions";
import { LOGIN_ROUTE } from "@/lib/routes";
import {
  webhookChannelSchema,
  type WebhookChannelInput,
  type WebhookChannelValues,
} from "@/lib/validation/channel";

/**
 * Форма «підключити вебхук»: адреса приймача → канал + секрет підпису.
 *
 * Відрізняється від сусідніх форм рівно одним, зате принциповим: у відповіді
 * приїздить **секрет**, який API віддає один-єдиний раз (`WebhookChannelCreated`,
 * `app/schemas/channel.py`). Тому після успіху форма не зникає мовчки, як у
 * пошти, а змінюється на екран із секретом — і не оновлює сторінку сама.
 * `router.refresh()` тут перемалював би список каналів і зніс би цей екран
 * разом із єдиною копією секрету.
 *
 * 🔴 Помилки адреси показуються **під полем**, а не банером, і це не косметика.
 * API віддає їх як 422 з власним кодом (`webhook_url_scheme`,
 * `webhook_url_private_host`, …) і **без** `details[].field` — див. обробник у
 * `app/core/errors.py`. Тобто `fieldErrors` порожній, і якби форма покладалася
 * тільки на нього, людина отримала б «щось не так» угорі, маючи рівно одне
 * поле, яке можна виправити. Мапінг код → поле лежить нижче, у `URL_ERROR_CODES`.
 */

/**
 * 422-коди, які стосуються саме адреси, а не запиту загалом.
 *
 * Перелічені дослівно з `app/webhook/errors.py`. ⚠️ Збірка про новий код там
 * **не дізнається**: коди приходять рядком у тілі відповіді, типу з них не
 * виведеш. Тому список треба звіряти руками, коли в бекенді додається новий
 * `WebhookUrlError`; ціна пропуску невелика й безпечна — помилка покажеться
 * банером над формою замість підпису під полем.
 */
const URL_ERROR_CODES: ReadonlySet<string> = new Set([
  "webhook_url_empty",
  "webhook_url_malformed",
  "webhook_url_scheme",
  "webhook_url_private_host",
  "webhook_url_unresolvable",
  // Pydantic не пропустив `AnyHttpUrl` — це теж про адресу, іншого поля тут немає.
  "validation_error",
]);

export function ConnectWebhook() {
  const router = useRouter();
  const [secret, setSecret] = useState<{ url: string; secret: string } | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<WebhookChannelInput, unknown, WebhookChannelValues>({
    resolver: zodResolver(webhookChannelSchema),
    defaultValues: { url: "" },
  });

  const onSubmit = async (values: WebhookChannelValues) => {
    setFormError(null);
    const result = await createWebhookChannelAction(values.url);

    if (!result.ok) {
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      if (URL_ERROR_CODES.has(result.code)) {
        form.setError("url", { message: result.message });
        return;
      }
      // Решта — не про адресу: канал вимкнено на сервері (503
      // `webhook_not_configured`), пошта акаунта не підтверджена (403). Правити
      // в полі нічого, тож і місце для такого повідомлення — над формою.
      setFormError(result.message);
      return;
    }
    setSecret({
      url: result.created.channel.webhook_url ?? values.url,
      secret: result.created.secret,
    });
  };

  if (secret !== null) {
    return (
      <WebhookSecret
        url={secret.url}
        secret={secret.secret}
        onDone={() => {
          // Тільки тепер: `refresh` підтягне свіжий список каналів, і форма
          // поступиться місцем картці підключеного вебхука.
          setSecret(null);
          router.refresh();
        }}
      />
    );
  }

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="w-full space-y-4">
        <FormAlert message={formError} />
        <FieldGroup>
          <TextField
            name="url"
            label="Адреса приймача"
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            placeholder="https://example.com/hooks/olx"
            description="Сюди піде POST із підписаним тілом на кожне нове оголошення. Адреса має бути публічною — на localhost і адреси внутрішньої мережі ми не ходимо."
          />
        </FieldGroup>
        <Button
          type="submit"
          size="lg"
          disabled={form.formState.isSubmitting}
          className="max-sm:w-full"
        >
          {form.formState.isSubmitting ? (
            <Spinner aria-hidden />
          ) : (
            <WebhookIcon aria-hidden data-icon="inline-start" />
          )}
          {form.formState.isSubmitting ? "Підключаємо…" : "Підключити вебхук"}
        </Button>
      </form>
    </FormProvider>
  );
}

/**
 * Секрет підпису — єдиний екран, де його видно.
 *
 * Кнопка «Готово» тут обов'язкова й не може бути автоматичним таймером: піти
 * з екрана має людина, яка вже зберегла рядок, а не той, хто відвернувся на
 * хвилину. Тому й `router.refresh()` викликається саме звідси.
 */
function WebhookSecret({
  url,
  secret,
  onDone,
}: {
  url: string;
  secret: string;
  onDone: () => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      // Копіювання може бути заборонене (немає https або дозволу). Рядок і так
      // на екрані — виділити його руками можна завжди, тож мовчимо.
      setCopied(false);
    }
  };

  return (
    <div className="w-full space-y-3">
      <p role="status" className="text-sm">
        Вебхук підключено: <b className="break-all">{url}</b>
      </p>
      <div className="space-y-2 rounded-lg border border-dashed p-3">
        <p className="text-sm font-medium">Секрет підпису — збережіть його зараз</p>
        <p className="text-muted-foreground text-xs leading-relaxed">
          Ми показуємо його один раз і більше не покажемо ніде. Ним підписане тіло кожного запиту:
          заголовок <code>X-Webhook-Signature: sha256=&lt;hex&gt;</code> — це HMAC-SHA256 від рядка{" "}
          <code>&lt;X-Webhook-Timestamp&gt;.&lt;тіло&gt;</code>. Загубили — підключіть ту саму
          адресу ще раз: канал лишиться той самий, а секрет обернеться, і старий перестане
          підходити.
        </p>
        <code
          data-testid="webhook-secret"
          className="bg-muted block rounded-md px-3 py-2 font-mono text-sm break-all"
        >
          {secret}
        </code>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={copy} className="max-sm:flex-1">
            {copied ? (
              <CheckIcon aria-hidden data-icon="inline-start" />
            ) : (
              <CopyIcon aria-hidden data-icon="inline-start" />
            )}
            {copied ? "Скопійовано" : "Скопіювати секрет"}
          </Button>
          <Button type="button" onClick={onDone} className="max-sm:flex-1">
            Готово, я зберіг
          </Button>
        </div>
      </div>
    </div>
  );
}
