# Datenschutz- und Artefaktprüfung vor dem RWTH-Push

Prüfdatum: 12.10.2026. Geprüft wurden alle getrackten Dateien des Sammelstandes, seine zusätzlichen Datei-Versionen/Committexte gegenüber dem frisch abgeholten RWTH-develop, die Autor-/Committermetadaten sowie auffällige Beispielkonfigurationen und das Jupyter-Notebook. Werte von Zugangsdaten werden hier nicht wiedergegeben.

## Konkrete Funde und Bereinigung

| Fund | Maßnahme | Grenze |
| --- | --- | --- |
| GitLab-Zugangstoken in `tools/sunpot/.env` | Datei aus dem getrackten Stand entfernt, lokale Kopie geleert; `.env.template` enthält leere Credentialfelder. | Derselbe Bestand ist bereits auf RWTH-develop vorhanden. Der Token ist potenziell kompromittiert und muss vom ausstellenden Registry-Konto widerrufen/ersetzt werden. Die Sunpot-Anmeldung verwendet die Registry `gitlab.lrz.de:5005`; die Konto-Verantwortlichen müssen den dort hinterlegten alten Token prüfen und sperren. Seine Gültigkeit wurde nicht getestet. |
| Konkreter Registry-Benutzer in Sunpot-YAML/Anleitung | Benutzer entfernt; private Konfiguration bleibt lokal, versioniert wird `config-sunpot.yml.template` mit leeren Zugangsfeldern. Docker-Login-Beispiel fordert den eigenen Benutzer an. | Keine Kontoänderung vorgenommen. Existierende Installationen ihre Konfiguration aus dem Template lokal anlegen bzw. beibehalten. |
| Persönliche Aufgabenadressierung in Dependency-/Übergabedokumenten | Durch rollenbezogene Angaben wie „Fachteam“ ersetzt. | Übliche Projekt-/Publikationsautoren und fachlich nötige Teamreferenzen werden nicht pauschal anonymisiert. |
| Lokale Zotero-Dateipfade in `joss/paper.bib` | 14 unbrauchbare lokale `file`-Felder entfernt; Literaturangaben bleiben erhalten. | Diese Felder waren schon im historischen Bestand vorhanden. |
| Gespeicherte Notebook-Ausgaben/Ausführungszustände | Alle sechs Ausgaben und Ausführungszähler entfernt. Der Quellcode und die Erklärungen bleiben bestehen. | Das Beispiel wurde nicht gegen eine produktive DB ausgeführt. |
| Konkrete interne IP im Dokumentationsbeispiel | Durch Dokumentationsadresse ersetzt. | Normale Containerpfade und Variablenreferenzen bleiben bestehen. |
| Unveröffentlichte Arbeits-/Mergehistorie | Bereinigten Baum in einen einzelnen Liefercommit auf `662aab36` übernommen. Die neuen Zwischenstände/Committexte werden nicht mit veröffentlicht. | Alte, bereits vorhandene RWTH-Geschichte wurde nicht verändert. Originalfixbranches bleiben lokal erhalten; Quell-SHAs sind Herkunftsangaben. |

## Ergebnis und Methode

Die erste vollständige Inventur prüfte 648 getrackte Dateiobjekte und 753 zusätzliche Datei-Versionen. Sie fand einen hochsignifikanten Token im bereits vorhandenen Sunpot-Altbestand und keinen weiteren Treffer für typische Tokens bzw. private Schlüssel in den zusätzlichen Datei-Versionen. Danach wurden die oben genannten Bereinigungen durchgeführt und der finale Stand nochmals geprüft.

Geprüft wurden unter anderem bekannte Token-/Private-Key-Muster, Literal-Credentials, persönliche Namen/Arbeitsnotizen, Home-Verzeichnisse, interne Adressen, lokale Exportartefakte, Notebook-Ausgaben und Dateien, die normale Suchwerkzeuge wegen `.gitignore` auslassen würden. Die Prüfung liest Git-Objekte direkt. Synthetische Credentials in Security-/Redaction-Tests und erkennbare öffentliche Demo-Defaults wurden von echten Zugangsdaten getrennt bewertet. Es wurde keine Tokenanmeldung zur Gültigkeitsprüfung versucht.

In den neuen bereinigten Änderungen wurden keine weiteren echten Zugangsdaten, privaten SSH-Schlüssel oder privaten Home-Pfade festgestellt. Das ist eine gezielte Inhaltsprüfung mit Muster-/Kontextsichtung, keine mathematische Garantie für unbekannte Geheimnisformate. Die üblichen öffentlichen Demo-Passwörter des Projekts sind keine geeigneten produktiven Credentials.

Die Autor-/Committermetadaten des Liefercommits verwenden weiterhin die vorhandene Git-Identität mit Uni-E-Mail. Wer diese anonymisieren möchte, muss vor dem ersten Push die gewünschte Noreply-/Autoridentität festlegen. Metadaten der bestehenden RWTH-Historie wurden nicht umgeschrieben.

## Bereits veröffentlichter Altbestand

RWTH-develop war beim Abgleich `48e23020ef7b94628b36551f70e08cd870ca7c05` und enthält `662aab36`. Dort ist die historische Sunpot-Credentialdatei bereits vorhanden. Ein sauberer neuer Commit entfernt sie aus der aktuellen Ansicht, nicht aus früheren Commits. Der Widerruf/Rotation des alten Tokens ist deshalb erforderlich; eine mögliche serverweite Historienbereinigung müsste separat mit den Repository-Verantwortlichen abgestimmt werden.

Die neue Git-Sicherung ist inkrementell und lässt bereits veröffentlichte Altobjekte weg. Zum Importieren wird ein RWTH-Clone mit der gemeinsamen Basis benötigt. Die SSH-Anmeldung funktioniert inzwischen. Es wurde kein Force-Push verwendet.

Die sieben betroffenen Sunpot-Credentialtests bestanden erneut mit acht bestandenen Subtests. Die übrigen technischen Grenzen und roten Gesamtsuiten bleiben im [Prüfbericht](VALIDATION.md) dokumentiert; diese Datenschutzbereinigung ist keine Releasefreigabe.

Finale Wiederholungsprüfung: 650 getrackte Dateiobjekte, 271 neue Datei-Versionen; keine hochsignifikanten Token-/Private-Key-Treffer und keine persönlichen Inhaltsnamen. Die verbliebenen Home-Pfade sind generische `/home/jovyan`-Container-Mountziele. Reduzierter Bericht ohne Credentialwerte: [privacy-results.json](privacy-results.json).
