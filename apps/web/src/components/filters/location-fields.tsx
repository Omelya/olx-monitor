"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useFormContext, useWatch } from "react-hook-form";

import { ComboboxField } from "@/components/form/combobox-field";
import { SelectField } from "@/components/form/select-field";
import { TextField } from "@/components/form/text-field";
import { InfoNote } from "@/components/info-note";
import { useCities, useDistricts, useRegions } from "@/lib/dictionaries/client";
import { toOptions } from "@/lib/dictionaries/options";
import { DISTANCE_OPTIONS, type FilterFormInput } from "@/lib/validation/filter";

/**
 * Каскад «область → місто → район».
 *
 * Окремий компонент, а не шматок форми: тут є власний стан — три довідники,
 * два з яких залежать від вибору вище.
 *
 * **Скидання при зміні області.** Місто з іншої області — це фільтр, який
 * мовчки нічого не знаходить: OLX сумлінно застосує обидва параметри й отримає
 * порожню видачу. Тому зміна області очищає місто, а зміна міста — район.
 *
 * **Район показуємо не завжди.** Райони має 13 міст із майже 30 тисяч
 * (`has_districts` у довіднику міст), і порожній селект «Район» біля кожного
 * села був би просто шумом.
 *
 * **Якщо довідник не приїхав — на його місці поле для id.** Це не запобіжник
 * «на випадок чого»: міст у снімку бекенда немає (їх 29 798), тож при
 * недоступному OLX і порожньому кеші список справді буде порожній. Втрачати
 * через це можливість створити фільтр не можна.
 *
 * **Радіус — четверте поле каскаду, і воно теж залежить від міста.** OLX
 * валідує цю залежність строго: `distance` без `city_id` — 400 `Distance
 * without location not allowed`, і область як якір **не годиться**
 * (`docs/olx-api/README.md`, §3.6.3). Тому поля просто немає, поки місто не
 * обране, а очищення міста прибирає радіус разом із районом.
 *
 * **Район і радіус — взаємовиключні.** Разом вони працюють, але міряють не те,
 * чого чекає людина: радіус відлічується **від району**, а не від центру міста
 * (§3.6.4 — 30 км від Печерського дають 14927, від Києва 15373). Бекенд таку
 * пару приймає навмисно (чужий фільтр із API має лишатись читабельним), а
 * розводить їх форма: обраний радіус ховає й очищає район, обраний район
 * повертає радіус у «тільки моє місто».
 */
export function LocationFields() {
  const { control, setValue } = useFormContext<FilterFormInput>();

  const regionValue = useWatch({ control, name: "region_id" }) ?? "";
  const cityValue = useWatch({ control, name: "city_id" }) ?? "";
  const districtValue = useWatch({ control, name: "district_id" }) ?? "";
  const distanceValue = useWatch({ control, name: "distance" }) ?? "";
  const hasRadius = distanceValue !== "" && distanceValue !== "0";

  const regions = useRegions();
  const cities = useCities(toId(regionValue));
  const districts = useDistricts(toId(cityValue));

  const regionOptions = useMemo(() => toOptions(regions.items), [regions.items]);
  const cityOptions = useMemo(() => toOptions(cities.items), [cities.items]);
  const districtOptions = useMemo(() => toOptions(districts.items), [districts.items]);

  // Скидання «на зміну», а не в обробнику комбобокса: значення може приїхати і
  // з поля ручного вводу, і з `reset()` форми — правило має бути одне на всіх.
  useResetOnChange(regionValue, () => {
    setValue("city_id", "", { shouldDirty: true });
    setValue("district_id", "", { shouldDirty: true });
    setValue("distance", "", { shouldDirty: true });
  });
  useResetOnChange(cityValue, () => {
    setValue("district_id", "", { shouldDirty: true });
    // Радіус без міста OLX відхиляє 400-кою — прибираємо разом із містом.
    setValue("distance", "", { shouldDirty: true });
  });
  // Взаємовиключність працює в обидва боки: у людини має лишатися можливість
  // передумати, не шукаючи, яке поле «блокує» інше.
  //
  // `radiusPicked` — саме «людина обрала радіус **у цьому сеансі**», а не
  // «радіус заданий». Різниця видно рівно на редагуванні: фільтр із
  // `district_id` **і** `distance` бекенд приймає навмисно (§3.6.4), і сховати
  // район, якого ніхто не чіпав, означало б тихо стерти його при збереженні —
  // те саме «звуження чужого фільтра», якого проєкт уникає скрізь.
  // Стан, а не ref: від нього залежить рендер (`showDistricts` нижче), і
  // мовчазна мутація ref-а лишила б поле району на екрані, коли він і так був
  // порожній — тобто рівно в найчастішому випадку.
  const [radiusPicked, setRadiusPicked] = useState(false);
  useResetOnChange(distanceValue, () => {
    setRadiusPicked(hasRadius);
    if (hasRadius) {
      setValue("district_id", "", { shouldDirty: true });
    }
  });
  useResetOnChange(districtValue, () => {
    if (districtValue !== "") {
      setRadiusPicked(false);
      setValue("distance", "", { shouldDirty: true });
    }
  });

  // `has_districts` приїжджає разом зі списком міст — окремий запит, щоб
  // дізнатися, чи є райони, не потрібен.
  const selectedCity = cities.items.find((city) => String(city.id) === cityValue);
  // Друга умова — про редагування збереженого фільтра: поки довідник міст їде
  // (або не приїхав узагалі), обраний район однаково має бути видимим.
  // Третя — взаємовиключність: обраний радіус ховає район. Умова саме
  // `radiusPicked`, а не `hasRadius`, — див. коментар біля стану вище.
  const showDistricts =
    ((selectedCity?.has_districts ?? false) || districtValue !== "") && !radiusPicked;
  // Радіус має сенс лише навколо міста; без нього поля просто немає.
  const showDistance = cityValue !== "";

  const dictionaryDown = regions.error !== null || cities.error !== null;

  return (
    <>
      {dictionaryDown ? (
        <InfoNote>
          Довідник OLX зараз недоступний, тому списку немає. Щоб це не блокувало створення фільтра,
          ідентифікатори можна ввести вручну — вони видно в адресі сторінки OLX (наприклад,{" "}
          <code>Київ = 268</code>).
        </InfoNote>
      ) : null}

      <div className="grid gap-5 sm:grid-cols-2">
        {regions.error ? (
          <TextField
            name="region_id"
            label="Область (ID)"
            inputMode="numeric"
            placeholder="25"
            description={regions.error}
          />
        ) : (
          <ComboboxField
            name="region_id"
            label="Область"
            options={regionOptions}
            placeholder="уся Україна"
            isLoading={regions.isLoading}
          />
        )}

        {cities.error ? (
          <TextField
            name="city_id"
            label="Місто (ID)"
            inputMode="numeric"
            placeholder="268"
            description={cities.error}
          />
        ) : (
          <ComboboxField
            name="city_id"
            label="Місто"
            options={cityOptions}
            placeholder={regionValue === "" ? "спершу оберіть область" : "уся область"}
            disabled={regionValue === ""}
            isLoading={cities.isLoading}
          />
        )}
      </div>

      {showDistance ? (
        <SelectField
          name="distance"
          label="Радіус пошуку"
          options={DISTANCE_OPTIONS_UI}
          placeholder="тільки моє місто"
          description={
            hasRadius
              ? "Разом із містом захопить сусідні населені пункти. Район при цьому знімається: OLX відлічував би радіус від нього, а не від міста."
              : "Скільки кілометрів навколо міста ще шукати. «Тільки моє місто» — без радіуса."
          }
        />
      ) : null}

      {showDistricts ? (
        districts.error ? (
          <TextField
            name="district_id"
            label="Район (ID)"
            inputMode="numeric"
            placeholder="17"
            description={districts.error}
          />
        ) : (
          <ComboboxField
            name="district_id"
            label="Район"
            options={districtOptions}
            placeholder="усе місто"
            isLoading={districts.isLoading}
            description="Райони є лише у великих містах."
          />
        )
      ) : null}
    </>
  );
}

/**
 * Пресети радіуса у вигляді, який чекає `<select>`.
 *
 * `0` тут — «тільки моє місто», а не «нуль кілометрів»: у OLX це одне й те саме
 * (§3.6.2), і ключ `distance` на виході форми просто зникає
 * (`lib/filters/params.ts`).
 */
const DISTANCE_OPTIONS_UI = DISTANCE_OPTIONS.map((km) => ({
  value: String(km),
  label: km === 0 ? "тільки моє місто" : `+${km} км`,
}));

/** Викликати `reset`, коли значення справді змінилося — але не на першому рендері. */
function useResetOnChange(value: string, reset: () => void): void {
  const previous = useRef(value);
  useEffect(() => {
    if (previous.current === value) {
      return;
    }
    previous.current = value;
    reset();
    // `reset` — свіже замикання на кожен рендер; ганяти ефект через нього
    // означало б скидати місто після кожного натискання клавіші в іншому полі.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
}

/** `"25"` → `25`; порожнє поле чи сміття → `null` («ще нема чого питати»). */
function toId(value: string): number | null {
  const parsed = Number(value);
  return value !== "" && Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}
