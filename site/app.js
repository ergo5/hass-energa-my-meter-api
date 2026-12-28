(() => {
  const translations = {
    pl: {
      pageTitle: "Energa My Meter API — Integracja Home Assistant (HA Marketplace / HACS)",
      navFeatures: "Funkcje",
      navSetup: "Konfiguracja",
      navSensors: "Sensory",
      navFaq: "FAQ",
      navCompare: "Dlaczego ta wersja",
      badgeHacs: "HA Marketplace / HACS Default",
      badgeApi: "Natywne REST API",
      badgeRegion: "Energa Operator (PL)",
      heroTitle: "Energa Mój Licznik w Home Assistant — stabilnie i bez scrapingu",
      heroLead:
        "Oficjalna w HA Marketplace / HACS integracja dla klientów Energa Operator. Łączy się bezpośrednio z natywnym REST API Mój Licznik, automatycznie liczy koszty w PLN i naprawia luki w historii Panelu Energia.",
      ctaHacs: "Dodaj w HACS (My Home Assistant)",
      ctaGuide: "Instrukcja konfiguracji",
      ctaGithub: "GitHub",
      statInstallsVal: "130+",
      statInstallsLbl: "aktywnych instancji HA",
      statTariffsVal: "G11 / G12 / G12w",
      statTariffsLbl: "obsługiwane taryfy",
      statGranularityVal: "1h",
      statGranularityLbl: "statystyki godzinowe",

      featuresTitle: "Dlaczego ta integracja?",
      featuresSub:
        "Zaprojektowana pod kątem stabilności, zgodności z oficjalnym HACS Default i bezbłędnych statystyk w Panelu Energia.",
      f1Title: "Natywne REST API",
      f1Desc:
        "Bezpośrednia komunikacja z API Energa Mój Licznik — lekkie odpowiedzi JSON zamiast kruchego parsowania HTML.",
      f2Title: "Gotowa pod Panel Energia",
      f2Desc:
        "Dedykowane encje statystyczne Panel Energia gwarantujące spójne wykresy bez nagłych skoków (spike-free).",
      f3Title: "Automatyczne koszty i rekompensata",
      f3Desc:
        "Wylicza koszty poboru oraz skumulowaną rekompensatę za eksport w PLN dla taryf 1- i 2-strefowych.",
      f4Title: "Taryfy G11, G12, G12w, G12r",
      f4Desc:
        "Automatyczne wykrywanie licznika dwustrefowego oraz osobne rozliczanie strefy szczytowej i pozaszczytowej.",
      f5Title: "Samonaprawa historii (Self-Healing)",
      f5Desc:
        "Funkcja Download History pobiera brakujące dane godzinowe i nadpisuje uszkodzone statystyki wraz z kosztami.",
      f6Title: "Bilans Prosumencki",
      f6Desc:
        "Śledzenie bilansu net-billing w kWh z konfigurowalnym współczynnikiem (domyślnie 0.8) i odczytem bazowym.",

      setupTitle: "Instalacja i konfiguracja",
      setupSub:
        "Od instalacji w HA Marketplace / HACS po poprawnie skonfigurowany Panel Energia z kosztami w PLN.",
      step1Title: "1. Instalacja przez HA Marketplace / HACS",
      step1Body:
        "Na HA 2026.11+ otwórz <strong>Ustawienia → Marketplace</strong> (na starszym HA: <strong>HACS → Integracje</strong>), wyszukaj <strong>Energa My Meter</strong> (lub kliknij przycisk powyżej) i zainstaluj. Na HA 2026.11+ pierwsza instalacja nie wymaga restartu.",
      step2Title: "2. Dodanie integracji i cennika",
      step2Body:
        "Przejdź do <strong>Ustawienia → Urządzenia i usługi → Dodaj integrację</strong>, wyszukaj <strong>Energa My Meter</strong> i zaloguj się danymi z aplikacji Mój Licznik. Następnie w menu <strong>Konfiguruj → Set Energy Prices</strong> ustaw stawki PLN/kWh.",
      step3Title: "3. Konfiguracja Panelu Energia",
      step3Body:
        "W <strong>Ustawienia → Dashboardy → Energia → Sieć elektryczna</strong> wybierz wyłącznie sensory z przedrostkiem <code>Panel Energia</code> (nie używaj sensorów dziennych ani stanu licznika).",

      tabG11: "Taryfa G11 (1-strefowa)",
      tabG12: "Taryfy G12 / G12w / G12r (2-strefowe)",
      g11Import:
        "<strong>Pobór z sieci:</strong> dodaj <code>Panel Energia Zużycie</code> → śledzenie kosztów: <em>Użyj encji śledzącej całkowity koszt</em> → wybierz <code>Panel Energia Zużycie Koszt</code>.",
      g11Export:
        "<strong>Oddanie do sieci (prosument):</strong> dodaj <code>Panel Energia Produkcja</code> → rekompensata: <em>Użyj encji śledzącej całkowitą wartość rekompensaty</em> → wybierz <code>Panel Energia Produkcja Rekompensata</code>.",
      g11Power:
        "<strong>Pomiar mocy:</strong> wybierz <em>Brak sensora mocy</em> (integracja dostarcza dane godzinowe energii).",
      g12Import:
        "<strong>Pobór z sieci:</strong> dodaj osobno <code>Panel Energia Strefa 1</code> (całkowity koszt: <code>Panel Energia Strefa 1 Koszt</code>) oraz <code>Panel Energia Strefa 2</code> (całkowity koszt: <code>Panel Energia Strefa 2 Koszt</code>).",
      g12Export:
        "<strong>Oddanie do sieci (prosument):</strong> dodaj osobno <code>Panel Energia Produkcja Strefa 1</code> (rekompensata: <code>Panel Energia Produkcja Strefa 1 Rekompensata</code>) oraz <code>Panel Energia Produkcja Strefa 2</code> (rekompensata: <code>Panel Energia Produkcja Strefa 2 Rekompensata</code>).",
      g12Power:
        "<strong>Pomiar mocy:</strong> wybierz <em>Brak sensora mocy</em> i zapisz konfigurację.",
      shot1Cap: "Konfiguracja poboru i produkcji dla taryfy G12/G12w — część 1",
      shot2Cap: "Konfiguracja rekompensaty za eksport — część 2",
      setupWarn:
        "<strong>Uwaga:</strong> Po zapisaniu Panel Energia może przez chwilę pokazywać „Encja niezdefiniowana”, a na liście encji sensory <code>Panel Energia</code> mają stan <code>unknown</code>. To normalne — przechowują wyłącznie statystyki długoterminowe i pojawią się na wykresach po najbliższym cyklu aktualizacji (zwykle do 1 godz.).",

      sensorsTitle: "Przegląd sensorów i domyślnych stawek",
      sensorsSub:
        "Integracja automatycznie dopasowuje tworzone encje do Twojej taryfy i typu licznika (odbiorca / prosument).",
      sTabEnergy: "Panel Energia",
      sTabDaily: "Dzienne i Stan licznika",
      sTabPrices: "Ceny i Prosument",
      sTabMeta: "Metadane",
      thSensor: "Nazwa encji",
      thDesc: "Opis",
      thUsage: "Zastosowanie",

      faqTitle: "Naprawa historii i częste pytania (FAQ)",
      faqSub: "Wszystko, co warto wiedzieć przy pierwszym uruchomieniu oraz po zmianie taryfy.",
      q1: "Dlaczego sensory „Panel Energia” mają stan unknown?",
      a1: "To zamierzone zachowanie. Encje <code>Panel Energia</code> zapisują dane bezpośrednio do bazy statystyk długoterminowych Home Assistanta, zamiast wystawiać stan bieżący. Do automatyzacji i szablonów używaj sensorów <code>Zużycie Dziś</code>, <code>Produkcja Dziś</code> oraz <code>Stan Licznika</code>.",
      q2: "Jak uzupełnić brakujące dane lub naprawić skoki na wykresach?",
      a2: "Wejdź w <strong>Ustawienia → Urządzenia i usługi → Energa My Meter → Konfiguruj → Download History</strong> i wskaż datę początkową. Integracja pobierze czyste dane godzinowe z API i przeliczy statystyki wraz z kosztami. W razie większych zmian możesz najpierw użyć <strong>Clear Energy Panel Statistics</strong>.",
      q3: "Dlaczego koszty nie pojawiają się w Panelu Energia?",
      a3: "Najczęstsza przyczyna to wybór opcji <em>Użyj encji z bieżącą ceną</em> (z <code>Cena Poboru</code>), która dla importowanych statystyk (stan <code>unknown</code>) zawsze daje <code>0,00 zł</code>. Dla poboru wybierz <strong>Użyj encji śledzącej całkowity koszt</strong> i wskaż <code>Panel Energia Zużycie Koszt</code> (G11) lub <code>Panel Energia Strefa 1 / 2 Koszt</code> (G12/G12w). Dla eksportu wybierz <em>Użyj encji śledzącej całkowitą wartość rekompensaty</em> (<code>Rekompensata</code>). Po zmianie stawek uruchom <strong>Download History</strong>.",
      q4: "Czy obsługiwana jest taryfa trójstrefowa G13?",
      a4: "Obecnie w pełni wspierane są taryfy <strong>G11</strong> oraz dwustrefowe <strong>G12, G12w, G12r</strong>. Taryfa G13 nie jest obecnie obsługiwana.",
      q5: "Co oznacza sensor „Data Aktywacji”?",
      a5: "Pokazuje datę aktywacji aplikacji mobilnej Mój Licznik (nie datę podpisania umowy z Energą) i jest dostępny dla kont prosumenckich.",

      compareTitle: "Dlaczego warto wybrać właśnie tę wersję?",
      compareSub:
        "To oficjalna, lekka i rekomendowana integracja dla większości użytkowników Energa Operator w Home Assistant.",
      recBadge: "Rekomendowana (HACS Default)",
      recTitle: "Energa My Meter API (ergo5)",
      rec1: "Oficjalnie w HACS Default — instalacja 1 kliknięciem bez ręcznego dodawania repozytorium",
      rec2: "Czysta architektura oparta wyłącznie o natywne API Home Assistanta (bez grzebania w SQLite/recorderze)",
      rec3: "Bezproblemowy Panel Energia (G11, G12, G12w, G12r), koszty w PLN i samonaprawa historii",
      rec4: "Najlepszy wybór dla odbiorców oraz prosumentów rozliczających się w Panelu Energia",
      altBadge: "Wariant niszowy",
      altTitle: "Kiedy rozważyć inny fork?",
      altBody:
        "Jeśli nie potrzebujesz symulacji <strong>12-miesięcznego wirtualnego magazynu energii (FIFO net-metering)</strong> ani cen dynamicznych PSE RCEm, ta wersja jest znacznie prostsza, lżejsza i stabilniejsza w utrzymaniu. Tylko do zaawansowanego rozliczania wirtualnego magazynu powstał osobny customowy fork <a href=\"https://github.com/lkusinski/hass-energa-my-meter-api-net\" target=\"_blank\" rel=\"noopener noreferrer\">lkusinski/hass-energa-my-meter-api-net</a>.",

      footerDisclaimer:
        "Integracja społecznościowa — nie jest oficjalnym produktem Energa Operator. Licencja MIT.",
      footerRepo: "Repozytorium GitHub",
      footerReleases: "Wydania (Releases)",
      footerIssues: "Zgłoś błąd",
      footerApi: "Dokumentacja API"
    },
    en: {
      pageTitle: "Energa My Meter API — Home Assistant Integration (HA Marketplace / HACS)",
      navFeatures: "Features",
      navSetup: "Setup",
      navSensors: "Sensors",
      navFaq: "FAQ",
      navCompare: "Why This Version",
      badgeHacs: "HA Marketplace / HACS Default",
      badgeApi: "Native REST API",
      badgeRegion: "Energa Operator (PL)",
      heroTitle: "Energa Mój Licznik in Home Assistant — reliable & scraping-free",
      heroLead:
        "Official HA Marketplace / HACS integration for Energa Operator customers in northern Poland. Connects directly to the native REST API, calculates costs in PLN, and auto-repairs Energy Dashboard statistics.",
      ctaHacs: "Add to HACS (My Home Assistant)",
      ctaGuide: "Setup Guide",
      ctaGithub: "GitHub",
      statInstallsVal: "130+",
      statInstallsLbl: "active HA instances",
      statTariffsVal: "G11 / G12 / G12w",
      statTariffsLbl: "supported tariffs",
      statGranularityVal: "1h",
      statGranularityLbl: "hourly statistics",

      featuresTitle: "Why this integration?",
      featuresSub:
        "Built for HACS Default compliance, stability, and spike-free Energy Dashboard statistics.",
      f1Title: "Native REST API",
      f1Desc:
        "Direct communication with Energa Mój Licznik API — lightweight JSON responses instead of fragile HTML scraping.",
      f2Title: "Energy Dashboard Ready",
      f2Desc:
        "Dedicated Panel Energia statistics entities ensuring consistent, spike-free hourly charts.",
      f3Title: "Automatic Cost & Compensation",
      f3Desc:
        "Calculates import costs and cumulative export compensation in PLN for single- and two-zone tariffs.",
      f4Title: "G11, G12, G12w, G12r Tariffs",
      f4Desc:
        "Automatic detection of two-zone meters with separate peak and off-peak tracking for import and export.",
      f5Title: "Self-Healing History Import",
      f5Desc:
        "Download History fetches missing hourly data and overwrites corrupted statistics including costs.",
      f6Title: "Prosumer Net-Billing Balance",
      f6Desc:
        "Tracks prosumer balance in kWh with configurable coefficient (default 0.8) and baseline meter readings.",

      setupTitle: "Installation & Setup",
      setupSub:
        "From HA Marketplace / HACS installation to a properly configured Energy Dashboard with PLN cost tracking.",
      step1Title: "1. Install via HA Marketplace / HACS",
      step1Body:
        "On HA 2026.11+ open <strong>Settings → Marketplace</strong> (on older HA: <strong>HACS → Integrations</strong>), search for <strong>Energa My Meter</strong> (or click the button above), and install. On HA 2026.11+ the first install does not require a restart.",
      step2Title: "2. Add integration & set prices",
      step2Body:
        "Go to <strong>Settings → Devices & Services → Add Integration</strong>, search for <strong>Energa My Meter</strong>, and sign in with your Mój Licznik credentials. Then open <strong>Configure → Set Energy Prices</strong>.",
      step3Title: "3. Configure Energy Dashboard",
      step3Body:
        "Go to <strong>Settings → Dashboards → Energy → Electricity grid</strong> and select only the <code>Panel Energia</code> entities (never use daily or meter state sensors here).",

      tabG11: "G11 Tariff (Single-Zone)",
      tabG12: "G12 / G12w / G12r (Two-Zone)",
      g11Import:
        "<strong>Grid consumption:</strong> add <code>Panel Energia Zużycie</code> → cost tracking: <em>Use entity tracking total cost</em> → select <code>Panel Energia Zużycie Koszt</code>.",
      g11Export:
        "<strong>Return to grid (prosumer):</strong> add <code>Panel Energia Produkcja</code> → compensation: <em>Use entity tracking total compensation</em> → select <code>Panel Energia Produkcja Rekompensata</code>.",
      g11Power:
        "<strong>Power measurement:</strong> select <em>No power sensor</em> (this integration provides hourly energy data only).",
      g12Import:
        "<strong>Grid consumption:</strong> add <code>Panel Energia Strefa 1</code> (total cost: <code>Panel Energia Strefa 1 Koszt</code>) and <code>Panel Energia Strefa 2</code> (total cost: <code>Panel Energia Strefa 2 Koszt</code>) separately.",
      g12Export:
        "<strong>Return to grid (prosumer):</strong> add <code>Panel Energia Produkcja Strefa 1</code> (compensation: <code>Panel Energia Produkcja Strefa 1 Rekompensata</code>) and <code>Panel Energia Produkcja Strefa 2</code> (compensation: <code>Panel Energia Produkcja Strefa 2 Rekompensata</code>).",
      g12Power:
        "<strong>Power measurement:</strong> select <em>No power sensor</em> and click Save.",
      shot1Cap: "G12/G12w consumption & production setup — part 1",
      shot2Cap: "Export compensation setup — part 2",
      setupWarn:
        "<strong>Note:</strong> After saving, the Energy Dashboard may temporarily show “Undefined entity”, and <code>Panel Energia</code> sensors show <code>unknown</code> in the entity list. This is expected — they store long-term statistics only and will populate charts on the next update cycle (usually within 1 hour).",

      sensorsTitle: "Sensors & Default Rates Reference",
      sensorsSub:
        "Entities are automatically created based on your tariff and meter capabilities (consumer vs prosumer).",
      sTabEnergy: "Panel Energia",
      sTabDaily: "Daily & Meter State",
      sTabPrices: "Prices & Prosumer",
      sTabMeta: "Metadata",
      thSensor: "Entity Name",
      thDesc: "Description",
      thUsage: "Usage",

      faqTitle: "History Repair & FAQ",
      faqSub: "Common questions during initial setup or after changing tariff rates.",
      q1: "Why do “Panel Energia” sensors show as unknown?",
      a1: "This is intentional. <code>Panel Energia</code> entities write directly to Home Assistant's long-term statistics database instead of holding a live state. For templates and automations, use <code>Zużycie Dziś</code>, <code>Produkcja Dziś</code>, or <code>Stan Licznika</code>.",
      q2: "How do I fill gaps or fix spikes in the Energy Dashboard?",
      a2: "Open <strong>Settings → Devices & Services → Energa My Meter → Configure → Download History</strong> and pick a start date. The integration fetches fresh hourly data and recalculates clean statistics and costs. For a full reset, run <strong>Clear Energy Panel Statistics</strong> first.",
      q3: "Why are costs not showing in the Energy Dashboard?",
      a3: "The most common cause is selecting <em>Use entity with current price</em> (with <code>Cena Poboru</code>), which always records <code>0.00 PLN</code> for externally imported statistics (state <code>unknown</code>). For grid consumption, select <strong>Use entity tracking total cost</strong> and pick <code>Panel Energia Zużycie Koszt</code> (G11) or <code>Panel Energia Strefa 1 / 2 Koszt</code> (G12/G12w). For export, use <em>Use entity tracking total compensation</em> (<code>Rekompensata</code>). After changing rates, run <strong>Download History</strong>.",
      q4: "Are three-zone tariffs (G13) supported?",
      a4: "Single-zone (<strong>G11</strong>) and two-zone tariffs (<strong>G12, G12w, G12r</strong>) are fully supported. G13 is not currently supported.",
      q5: "What does the “Data Aktywacji” sensor show?",
      a5: "It shows the Mój Licznik mobile app activation date (not the utility contract signing date) and is only available for prosumer accounts.",

      compareTitle: "Why choose this integration?",
      compareSub:
        "This is the official, lightweight, and recommended integration for most Energa Operator users in Home Assistant.",
      recBadge: "Recommended (HACS Default)",
      recTitle: "Energa My Meter API (ergo5)",
      rec1: "Official HACS Default repository — 1-click install with no custom repository needed",
      rec2: "Clean architecture using native Home Assistant APIs only (no custom SQLite/recorder hacks)",
      rec3: "Reliable Energy Dashboard (G11, G12, G12w, G12r), PLN costs, and self-healing history",
      rec4: "Best choice for regular consumers and prosumers using the standard Energy Dashboard",
      altBadge: "Niche alternative",
      altTitle: "When to consider another fork?",
      altBody:
        "Unless you specifically need <strong>12-month virtual energy bank (FIFO net-metering)</strong> simulation or PSE RCEm dynamic spot pricing, this official version is much simpler, lighter, and easier to maintain. Only for virtual energy bank accounting, a separate custom fork exists at <a href=\"https://github.com/lkusinski/hass-energa-my-meter-api-net\" target=\"_blank\" rel=\"noopener noreferrer\">lkusinski/hass-energa-my-meter-api-net</a>.",

      footerDisclaimer:
        "Community integration — not affiliated with Energa Operator. MIT License.",
      footerRepo: "GitHub Repository",
      footerReleases: "Releases",
      footerIssues: "Report an Issue",
      footerApi: "API Reference"
    }
  };

  let currentLang = localStorage.getItem("energa_lang") || "pl";
  let currentTheme = localStorage.getItem("energa_theme") || "dark";

  function applyTheme(theme) {
    currentTheme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("energa_theme", theme);
    const btn = document.getElementById("theme-toggle");
    if (btn) btn.textContent = theme === "dark" ? "☀️ Light" : "🌙 Dark";
  }

  function applyLang(lang) {
    currentLang = lang;
    localStorage.setItem("energa_lang", lang);
    document.documentElement.lang = lang;
    const dict = translations[lang];
    document.title = dict.pageTitle;

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (dict[key] !== undefined) el.textContent = dict[key];
    });

    document.querySelectorAll("[data-i18n-html]").forEach((el) => {
      const key = el.getAttribute("data-i18n-html");
      if (dict[key] !== undefined) el.innerHTML = dict[key];
    });

    const btn = document.getElementById("lang-toggle");
    if (btn) btn.textContent = lang === "pl" ? "🇬🇧 EN" : "🇵🇱 PL";
  }

  function initTabs() {
    document.querySelectorAll("[data-tab-group]").forEach((group) => {
      const buttons = group.querySelectorAll(".tab-btn");
      buttons.forEach((btn) => {
        btn.addEventListener("click", () => {
          const targetId = btn.getAttribute("data-target");
          buttons.forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          group.querySelectorAll(".tab-panel").forEach((panel) => {
            panel.classList.toggle("active", panel.id === targetId);
          });
        });
      });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    applyTheme(currentTheme);
    applyLang(currentLang);
    initTabs();

    document.getElementById("lang-toggle")?.addEventListener("click", () => {
      applyLang(currentLang === "pl" ? "en" : "pl");
    });

    document.getElementById("theme-toggle")?.addEventListener("click", () => {
      applyTheme(currentTheme === "dark" ? "light" : "dark");
    });
  });
})();
