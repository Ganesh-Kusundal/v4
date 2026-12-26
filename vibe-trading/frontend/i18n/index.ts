import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import en from "./locales/en.json";

// English only: no language detection, so a browser locale or an old
// `i18nextLng` value in localStorage has no effect.
i18n.use(initReactI18next).init({
  resources: {
    en: { translation: en },
  },
  initAsync: false,
  lng: "en",
  fallbackLng: "en",
  interpolation: { escapeValue: false },
});

export default i18n;
