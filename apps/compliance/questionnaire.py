"""Identyfikatory odpowiedzi i polskie etykiety z projektu IAP-130.

Powiązana strona Confluence zawiera podstawy prawne i wyjątki. Po przeglądzie
zespołu należy uzgodnić z nią etykiety odpowiedzi.
"""

IAP130_URL = "https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69702761"

PROHIBITED_CHOICES = (
    (
        "prohibited_manipulation",
        "Manipulacja lub wprowadzanie w błąd ogranicza świadomy wybór i powoduje lub może powodować poważną szkodę.",
    ),
    (
        "prohibited_exploitation_of_vulnerability",
        "Wykorzystanie podatności związanej z wiekiem, niepełnosprawnością lub sytuacją społeczną albo ekonomiczną może powodować poważną szkodę.",
    ),
    (
        "prohibited_nonconsensual_intimate_content",
        "Generowanie lub modyfikowanie realistycznych intymnych materiałów przedstawiających możliwą do zidentyfikowania osobę bez wymaganej zgody.",
    ),
    (
        "prohibited_child_sexual_abuse_content",
        "Generowanie lub modyfikowanie materiałów seksualnego wykorzystywania dzieci wskazanych w przepisie.",
    ),
    (
        "prohibited_social_scoring",
        "Scoring społeczny prowadzi do krzywdzącego, nieuzasadnionego lub nieproporcjonalnego traktowania.",
    ),
    (
        "prohibited_crime_prediction_from_profiling_only",
        "Przewidywanie popełnienia przestępstwa wyłącznie na podstawie profilowania osoby lub jej cech osobowości.",
    ),
    (
        "prohibited_untargeted_face_scraping",
        "Nieukierunkowane pobieranie wizerunków z internetu lub monitoringu do bazy rozpoznawania twarzy.",
    ),
    (
        "prohibited_emotion_in_work_or_education",
        "Wnioskowanie o emocjach z danych biometrycznych w pracy lub edukacji poza celem medycznym albo bezpieczeństwa.",
    ),
    (
        "prohibited_sensitive_biometric_inference",
        "Wywodzenie określonych w art. 5 chronionych cech osób z danych biometrycznych, poza wyjątkami.",
    ),
    (
        "prohibited_public_realtime_biometric_identification",
        "Zdalna identyfikacja biometryczna na żywo w przestrzeni publicznej dla organów ścigania bez spełnienia warunków wyjątku.",
    ),
    ("prohibited_none", "Żadna z powyższych praktyk zakazanych."),
)

PRODUCT_CHOICES = (
    ("regulated_safety_product_yes", "Tak, wszystkie warunki są spełnione."),
    ("regulated_safety_product_no", "Nie, co najmniej jeden warunek nie jest spełniony."),
)

HIGH_RISK_CHOICES = (
    ("high_remote_biometric_identification", "Zdalna identyfikacja biometryczna osób, poza samą weryfikacją tożsamości 1:1."),
    ("high_biometric_sensitive_categorisation", "Kategoryzacja biometryczna według wrażliwych lub chronionych cech."),
    ("high_emotion_recognition", "Rozpoznawanie emocji lub zamiarów osób na podstawie danych biometrycznych."),
    ("high_critical_infrastructure_safety", "Element bezpieczeństwa zarządzania krytyczną infrastrukturą, ruchem drogowym lub zaopatrzeniem w media."),
    ("high_education_admission", "Decydowanie o dostępie, przyjęciu lub przydziale osoby w edukacji albo szkoleniu zawodowym."),
    ("high_learning_outcome_assessment", "Ocena efektów uczenia się osób."),
    ("high_education_level_access", "Ocena poziomu kształcenia dostępnego osobie."),
    ("high_exam_misconduct_detection", "Monitorowanie lub wykrywanie niedozwolonego zachowania podczas testów w edukacji."),
    ("high_recruitment_and_selection", "Rekrutacja lub wybór osób, w tym kierowanie ogłoszeń, filtrowanie podań lub ocena kandydatów."),
    ("high_employment_management", "Decyzje o pracy, awansie lub zakończeniu współpracy, przydział zadań albo monitorowanie i ocena osób pracujących."),
    ("high_public_benefits_access", "Ocena prawa osób do podstawowych świadczeń lub usług publicznych i decyzje o tych świadczeniach."),
    ("high_personal_credit_assessment", "Ocena zdolności kredytowej lub scoring kredytowy osób fizycznych, poza wykrywaniem oszustw finansowych."),
    ("high_life_or_health_insurance_pricing", "Ocena ryzyka lub ustalanie cen ubezpieczenia na życie albo zdrowotnego osób fizycznych."),
    ("high_emergency_dispatch_or_triage", "Ocena zgłoszeń alarmowych, kierowanie służb ratunkowych lub ocena stanu zdrowia w nagłych wypadkach."),
    ("high_law_enforcement_victim_risk", "Ocena ryzyka, że osoba stanie się ofiarą przestępstwa, dla organów ścigania."),
    ("high_law_enforcement_polygraph", "Wariograf lub podobne narzędzie dla organów ścigania."),
    ("high_law_enforcement_evidence", "Ocena wiarygodności dowodów w postępowaniu dotyczącym przestępstwa."),
    ("high_law_enforcement_crime_risk", "Dozwolona prawem ocena ryzyka popełnienia przestępstwa lub cech osoby dla organów ścigania."),
    ("high_law_enforcement_profiling", "Profilowanie osób podczas wykrywania lub ścigania przestępstw."),
    ("high_migration_polygraph", "Wariograf lub podobne narzędzie w zarządzaniu migracją, azylem lub granicami."),
    ("high_migration_person_risk", "Ocena ryzyka stwarzanego przez osobę wjeżdżającą lub przebywającą w państwie członkowskim."),
    ("high_asylum_visa_residence_review", "Wsparcie rozpatrywania wniosku o azyl, wizę lub pobyt albo związanej z nim oceny dowodów."),
    ("high_migration_person_identification", "Identyfikacja osób w zarządzaniu migracją, azylem lub granicami, poza samą weryfikacją dokumentów podróży."),
    ("high_justice_decision_support", "Wsparcie organu wymiaru sprawiedliwości w badaniu faktów, interpretacji lub stosowaniu prawa."),
    ("high_election_or_referendum_influence", "Wpływanie na wynik wyborów lub referendum albo zachowanie głosujących."),
    ("high_use_none", "Żadne z powyższych zastosowań."),
)

TRANSPARENCY_CHOICES = (
    ("transparency_nonobvious_ai_interaction", "Jako dostawca zapewniamy bezpośrednią interakcję z AI, która nie jest oczywista dla osoby."),
    ("transparency_synthetic_output_marking", "Jako dostawca udostępniamy system tworzący syntetyczne treści wymagające oznaczenia."),
    ("transparency_deepfake_disclosure", "Jako podmiot stosujący użyjemy systemu do tworzenia lub zmiany deepfake wymagającego ujawnienia."),
    ("transparency_public_interest_text", "Jako podmiot stosujący opublikujemy tekst AI o sprawie interesu publicznego wymagający ujawnienia."),
    (
        "transparency_biometric_categorisation_or_emotion_recognition",
        "Jako podmiot stosujący użyjemy rozpoznawania emocji lub kategoryzacji biometrycznej wymagającej poinformowania osób.",
    ),
    ("transparency_none", "Żadna z powyższych sytuacji."),
)
