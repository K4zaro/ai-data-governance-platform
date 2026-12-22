"""Identyfikatory i pełne polskie treści opcji z projektu IAP-130.

Warunki i wyjątki prawne opisano na powiązanej stronie Confluence.
"""

IAP130_URL = "https://devtools.wi.pb.edu.pl/confluence/pages/viewpage.action?pageId=69702761"

PROHIBITED_CHOICES = (
    ('prohibited_manipulation', 'System stosuje techniki podprogowe poza świadomością osoby albo celowe techniki manipulacyjne lub wprowadzające w błąd, których celem lub skutkiem jest istotna zmiana zachowania przez ograniczenie zdolności do świadomego wyboru, prowadząca do decyzji, której osoba inaczej by nie podjęła, z poważną szkodą lub ryzykiem jej wystąpienia.'),
    ('prohibited_exploitation_of_vulnerability', 'System wykorzystuje podatność osób związaną z wiekiem, niepełnosprawnością albo szczególną sytuacją społeczną lub ekonomiczną, a celem lub skutkiem jest istotna zmiana ich zachowania powodująca poważną szkodę lub uzasadnione prawdopodobieństwo jej wystąpienia.'),
    ('prohibited_nonconsensual_intimate_content', 'System generuje lub modyfikuje realistyczne intymne materiały dotyczące możliwej do zidentyfikowania osoby bez wymaganej zgody, a jego wprowadzenie do obrotu, oddanie do użytku lub użycie spełnia warunki zakazu opisane poniżej.'),
    ('prohibited_child_sexual_abuse_content', 'System generuje lub modyfikuje materiały lub przedstawienia związane z seksualnym wykorzystywaniem dzieci określone w przepisie, a jego wprowadzenie do obrotu, oddanie do użytku lub użycie spełnia warunki zakazu opisane poniżej.'),
    ('prohibited_social_scoring', 'System ocenia lub klasyfikuje osoby albo ich grupy przez pewien czas na podstawie zachowań społecznych lub znanych, wywnioskowanych albo przewidywanych cech osobistych, co prowadzi do krzywdzącego lub niekorzystnego traktowania w innym kontekście społecznym niż kontekst zebrania danych albo do traktowania nieuzasadnionego lub nieproporcjonalnego do zachowania społecznego lub jego wagi.'),
    ('prohibited_crime_prediction_from_profiling_only', 'System przewiduje ryzyko popełnienia przestępstwa przez osobę wyłącznie na podstawie jej profilowania albo oceny cech osobowości.'),
    ('prohibited_untargeted_face_scraping', 'System tworzy lub rozbudowuje bazę rozpoznawania twarzy przez nieukierunkowane pobieranie wizerunków z internetu albo monitoringu.'),
    ('prohibited_emotion_in_work_or_education', 'System wnioskuje o emocjach osób na podstawie danych biometrycznych w pracy lub instytucjach edukacyjnych z przyczyn innych niż medyczne lub związane z bezpieczeństwem.'),
    ('prohibited_sensitive_biometric_inference', 'System indywidualnie kategoryzuje osoby na podstawie danych biometrycznych, aby wywnioskować ich rasę, poglądy polityczne, przynależność związkową, przekonania religijne lub światopoglądowe, życie seksualne albo orientację seksualną, poza wyjątkami określonymi w przepisie.'),
    ('prohibited_public_realtime_biometric_identification', 'System będzie używany do zdalnej identyfikacji biometrycznej w czasie rzeczywistym w przestrzeni publicznej do celów ścigania przestępstw, bez spełnienia warunków dopuszczających wyjątek.'),
    ('prohibited_none', 'Żadna z powyższych praktyk zakazanych nie występuje.'),
)

PRODUCT_CHOICES = (
    ('regulated_safety_product_yes', 'Tak, wszystkie warunki z pytania i podpowiedzi są spełnione.'),
    ('regulated_safety_product_no', 'Nie, co najmniej jeden z warunków nie jest spełniony.'),
)

HIGH_RISK_CHOICES = (
    ('high_remote_biometric_identification', 'Zdalna identyfikacja biometryczna osób.'),
    ('high_biometric_sensitive_categorisation', 'Kategoryzacja biometryczna przez wnioskowanie o wrażliwych lub chronionych cechach osób.'),
    ('high_emotion_recognition', 'Rozpoznawanie lub wnioskowanie o emocjach albo zamiarach osób na podstawie danych biometrycznych.'),
    ('high_critical_infrastructure_safety', 'Element związany z bezpieczeństwem zarządzania krytyczną infrastrukturą cyfrową, ruchem drogowym lub zaopatrzeniem w wodę, gaz, ciepło albo energię.'),
    ('high_education_admission', 'Decydowanie o dostępie, przyjęciu albo przydziale osoby do instytucji edukacyjnej lub szkolenia zawodowego.'),
    ('high_learning_outcome_assessment', 'Ocena efektów uczenia się osób.'),
    ('high_education_level_access', 'Ocena poziomu kształcenia, jaki osoba otrzyma lub do jakiego będzie mogła mieć dostęp.'),
    ('high_exam_misconduct_detection', 'Monitorowanie lub wykrywanie niedozwolonego zachowania uczniów podczas testów.'),
    ('high_recruitment_and_selection', 'Rekrutacja lub wybór osób, w tym kierowanie ogłoszeń, filtrowanie podań lub ocena kandydatów.'),
    ('high_employment_management', 'Decyzje o warunkach stosunków związanych z pracą, awansie lub zakończeniu takich stosunków umownych; przydzielanie zadań na podstawie cech lub zachowania osób; monitorowanie lub ocena ich wyników i zachowania.'),
    ('high_public_benefits_access', 'Ocena prawa osób do podstawowych świadczeń lub usług publicznych, ich przyznawania, ograniczania, odwoływania albo żądania zwrotu.'),
    ('high_personal_credit_assessment', 'Ocena zdolności kredytowej osób fizycznych albo ustalanie ich scoringu kredytowego.'),
    ('high_life_or_health_insurance_pricing', 'Ocena ryzyka lub ustalanie cen ubezpieczenia na życie albo zdrowotnego osób fizycznych.'),
    ('high_emergency_dispatch_or_triage', 'Ocena zgłoszeń alarmowych, kierowanie lub ustalanie priorytetu wysyłania służb ratunkowych albo ocena stanu zdrowia pacjentów w nagłych wypadkach.'),
    ('high_law_enforcement_victim_risk', 'Ocena ryzyka, że osoba stanie się ofiarą przestępstwa, przez organy ścigania lub w ich imieniu.'),
    ('high_law_enforcement_polygraph', 'Wariograf lub podobne narzędzie używane przez organy ścigania lub w ich imieniu.'),
    ('high_law_enforcement_evidence', 'Ocena wiarygodności dowodów w postępowaniu dotyczącym przestępstwa.'),
    ('high_law_enforcement_crime_risk', 'Ocena ryzyka popełnienia lub ponownego popełnienia przestępstwa przez osobę albo ocena cech osobowości, cech charakterystycznych lub wcześniejszych zachowań przestępczych osób lub grup w kontekście ścigania przestępstw, w zakresie dozwolonym prawem.'),
    ('high_law_enforcement_profiling', 'Profilowanie osób podczas wykrywania lub ścigania przestępstw albo prowadzenia postępowań przygotowawczych.'),
    ('high_migration_polygraph', 'Wariograf lub podobne narzędzie w zarządzaniu migracją, azylem lub granicami.'),
    ('high_migration_person_risk', 'Ocena ryzyka stwarzanego przez osobę zamierzającą wjechać lub przebywającą na terytorium państwa członkowskiego.'),
    ('high_asylum_visa_residence_review', 'Wsparcie rozpatrywania wniosku o azyl, wizę lub pobyt, skargi albo związanej z nimi oceny dowodów.'),
    ('high_migration_person_identification', 'Wykrywanie, rozpoznawanie lub identyfikacja osób w zarządzaniu migracją, azylem lub granicami.'),
    ('high_justice_decision_support', 'Wsparcie organu wymiaru sprawiedliwości w badaniu faktów, interpretacji prawa lub zastosowaniu prawa do sprawy, także w alternatywnym rozwiązywaniu sporów.'),
    ('high_election_or_referendum_influence', 'Wywieranie wpływu na wynik wyborów lub referendum albo zachowanie osób podczas głosowania.'),
    ('high_use_none', 'Żadne z powyższych zastosowań.'),
)

TRANSPARENCY_CHOICES = (
    ('transparency_nonobvious_ai_interaction', 'Jako dostawca zapewniamy system przeznaczony do bezpośredniej interakcji z osobami fizycznymi, dla których fakt interakcji z AI nie jest oczywisty.'),
    ('transparency_synthetic_output_marking', 'Jako dostawca udostępniamy system generujący syntetyczny dźwięk, obraz, wideo lub tekst, którego wynik wymaga oznaczenia w formacie nadającym się do odczytu maszynowego i umożliwiającym wykrycie sztucznego pochodzenia lub modyfikacji.'),
    ('transparency_deepfake_disclosure', 'Jako podmiot stosujący użyjemy systemu do generowania lub modyfikowania obrazów, dźwięku albo wideo stanowiących deepfake, którego sztuczne pochodzenie trzeba ujawnić.'),
    ('transparency_public_interest_text', 'Jako podmiot stosujący opublikujemy tekst wygenerowany lub zmieniony przez AI, aby informować społeczeństwo o sprawie interesu publicznego, i ma zastosowanie obowiązek ujawnienia.'),
    ('transparency_biometric_categorisation_or_emotion_recognition', 'Jako podmiot stosujący wykorzystamy system rozpoznawania emocji lub kategoryzacji biometrycznej, o którego działaniu należy poinformować osoby nim objęte.'),
    ('transparency_none', 'Żadna z powyższych sytuacji nie występuje po uwzględnieniu wskazanych wyjątków.'),
)
