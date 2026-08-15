"use client";

import { useEffect, useMemo, useRef } from "react";
import { useFormContext, useWatch } from "react-hook-form";

import { ComboboxField } from "@/components/form/combobox-field";
import { TextField } from "@/components/form/text-field";
import { InfoNote } from "@/components/info-note";
import { useCities, useDistricts, useRegions } from "@/lib/dictionaries/client";
import { toOptions } from "@/lib/dictionaries/options";
import type { FilterFormInput } from "@/lib/validation/filter";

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
 */
export function LocationFields() {
  const { control, setValue } = useFormContext<FilterFormInput>();

  const regionValue = useWatch({ control, name: "region_id" }) ?? "";
  const cityValue = useWatch({ control, name: "city_id" }) ?? "";
  const districtValue = useWatch({ control, name: "district_id" }) ?? "";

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
  });
  useResetOnChange(cityValue, () => setValue("district_id", "", { shouldDirty: true }));

  // `has_districts` приїжджає разом зі списком міст — окремий запит, щоб
  // дізнатися, чи є райони, не потрібен.
  const selectedCity = cities.items.find((city) => String(city.id) === cityValue);
  // Друга умова — про редагування збереженого фільтра: поки довідник міст їде
  // (або не приїхав узагалі), обраний район однаково має бути видимим.
  const showDistricts = (selectedCity?.has_districts ?? false) || districtValue !== "";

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
