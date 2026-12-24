// Kopplung mit der Steuerbox: per QR-Code (SHIP Pairing Service) oder durch Eintragen ihrer SKI.
package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/enbility/eebus-go/api"
	shipapi "github.com/enbility/ship-go/api"
	"rsc.io/qr"
)

type Kopplung struct {
	SKI         string  `json:"ski"`
	Fingerprint string  `json:"fingerprint"`
	ShipID      string  `json:"ship_id"`
	Zeit        float64 `json:"zeit"`
}

func (k Kopplung) identitaet() shipapi.ServiceIdentity {
	i := shipapi.NewServiceIdentity(k.SKI, k.Fingerprint, k.ShipID)
	i.PairingType = shipapi.PairingTypeAddCu
	return i
}

func gueltigeSKI(ski string) bool {
	b, err := hex.DecodeString(ski)
	return err == nil && len(b) == 20
}

// Das Geheimnis steht im QR-Code. Es wird einmal erzeugt und bleibt.
func geheimnis(ordner string) (shipapi.PairingSecret, error) {
	pfad := filepath.Join(ordner, "spsec")
	b, err := os.ReadFile(pfad)
	if errors.Is(err, os.ErrNotExist) {
		s := make([]byte, 16)
		if _, err = rand.Read(s); err != nil {
			return nil, err
		}
		return s, os.WriteFile(pfad, []byte(hex.EncodeToString(s)), 0o600)
	}
	if err != nil {
		return nil, err
	}
	s, err := hex.DecodeString(strings.TrimSpace(string(b)))
	if err == nil && len(s) != 16 {
		err = errors.New("spsec hat nicht 16 Byte")
	}
	return s, err
}

// Eigene Kennung der Installation, sie geht als Seriennummer in die SHIP-ID. Einmal aus Zeitpunkt, Stammdaten
// (Anlagenname, Adresse) und Zufall gebildet und gespeichert: spätere Änderungen lösen keine Kopplung.
// Aus dem Hash lässt sich nichts zurücklesen; der Zufall verhindert auch das Durchprobieren von Adressen.
func kennung(ordner, daten string) (string, error) {
	pfad := filepath.Join(ordner, "kennung")
	b, err := os.ReadFile(pfad)
	if err == nil {
		s := strings.TrimSpace(string(b))
		if x, e := hex.DecodeString(s); e != nil || len(x) != 8 {
			return "", errors.New("kennung hat nicht 16 Hex-Zeichen")
		}
		return s, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return "", err
	}
	zufall := make([]byte, 16)
	if _, err = rand.Read(zufall); err != nil {
		return "", err
	}
	stamm, err := os.ReadFile(filepath.Join(daten, "konfig", "stammdaten.json"))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return "", err
	}
	h := sha256.New()
	h.Write([]byte(time.Now().Format(time.RFC3339Nano)))
	h.Write(stamm)
	h.Write(zufall)
	s := hex.EncodeToString(h.Sum(nil)[:8])
	if err = os.WriteFile(pfad+".tmp", []byte(s), 0o640); err != nil {
		return "", err
	}
	return s, os.Rename(pfad+".tmp", pfad)
}

// Merkt sich angenommene Kopplungsanfragen, damit eine alte nicht wiederholt werden kann.
type ringpuffer struct{ pfad string }

type ringInhalt struct {
	Eintraege []shipapi.DigestEntry `json:"eintraege"`
	Naechster int                   `json:"naechster"`
}

func (r ringpuffer) LoadRingBuffer() ([]shipapi.DigestEntry, int, error) {
	var i ringInhalt
	b, err := os.ReadFile(r.pfad)
	if errors.Is(err, os.ErrNotExist) {
		return nil, 0, nil
	}
	if err == nil {
		err = json.Unmarshal(b, &i)
	}
	return i.Eintraege, i.Naechster, err
}

func (r ringpuffer) SaveRingBuffer(e []shipapi.DigestEntry, n int) error {
	return schreibe(r.pfad, ringInhalt{e, n})
}

func ladeKopplung(ordner string) (*Kopplung, error) {
	b, err := os.ReadFile(filepath.Join(ordner, "kopplung.json"))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	k := &Kopplung{}
	return k, json.Unmarshal(b, k)
}

// Aufrufer hält d.mu.
func (d *dienst) speichereKopplung() {
	pfad := filepath.Join(d.ordner, "kopplung.json")
	var err error
	if d.kopplung == nil {
		if err = os.Remove(pfad); errors.Is(err, os.ErrNotExist) {
			err = nil
		}
	} else {
		err = schreibe(pfad, d.kopplung)
	}
	if err != nil {
		log.Println("Kopplung speichern:", err)
	}
}

// erlaubt: nur die eingetragene oder per QR gekoppelte Gegenstelle darf schreiben. Aufrufer hält d.mu.
func (d *dienst) erlaubt(ski string) bool {
	return ski != "" && (ski == d.konfig.SKI || d.kopplung != nil && ski == d.kopplung.SKI)
}

// Die SKI der per QR gekoppelten Box ist oft erst beim Verbinden bekannt; erkannt wird sie am Zertifikat.
func (d *dienst) merkeSKI(id shipapi.ServiceIdentity) {
	d.mu.Lock()
	defer d.mu.Unlock()
	k := d.kopplung
	if k != nil && id.SKI != "" && id.SKI != k.SKI && id.Fingerprint != "" && strings.EqualFold(id.Fingerprint, k.Fingerprint) {
		k.SKI = id.SKI
		d.speichereKopplung()
	}
}

func (d *dienst) ServiceAutoTrusted(_ api.ServiceInterface, id shipapi.ServiceIdentity) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.kopplung = &Kopplung{SKI: id.SKI, Fingerprint: id.Fingerprint, ShipID: id.ShipID, Zeit: float64(time.Now().UnixMilli()) / 1000}
	d.speichereKopplung()
	d.protokoll("gekoppelt", map[string]any{"ski": id.SKI, "fingerprint": id.Fingerprint})
}

func (d *dienst) ServiceAutoTrustFailed(_ api.ServiceInterface, id shipapi.ServiceIdentity, grund error) {
	d.protokoll("kopplung_abgelehnt", map[string]any{"fingerprint": id.Fingerprint, "grund": grund.Error()})
}

func (d *dienst) ServiceAutoTrustRemoved(_ api.ServiceInterface, id shipapi.ServiceIdentity, grund string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.kopplung != nil && strings.EqualFold(id.Fingerprint, d.kopplung.Fingerprint) {
		d.kopplung = nil
		d.speichereKopplung()
		d.protokoll("entkoppelt", map[string]any{"grund": grund})
	}
}

// QR-Text und -Bild für die Oberfläche. Enthält das Geheimnis, deshalb nicht unter bericht/.
func schreibeQR(ordner, text, ski string) error {
	c, err := qr.Encode(text, qr.M)
	if err != nil {
		return err
	}
	return schreibe(filepath.Join(ordner, "qr.json"), map[string]any{"text": text, "ski": ski, "png": base64.StdEncoding.EncodeToString(c.PNG())})
}

// Verbindungsdienst, soweit die Kopplung ihn braucht
type koppler interface {
	RegisterRemoteService(shipapi.ServiceIdentity)
	UnregisterRemoteService(shipapi.ServiceIdentity)
}

// pruefeAuftraege setzt um, was die Oberfläche geändert hat: neue SKI oder „Trennen“.
// Aufrufer hält d.mu NICHT: die Bibliothek ruft dabei zurück.
func (d *dienst) pruefeAuftraege(s koppler) {
	var alt []shipapi.ServiceIdentity
	var neu string
	marke := filepath.Join(d.ordner, "trennen")

	d.mu.Lock()
	if _, err := os.Stat(marke); err == nil && os.Remove(marke) == nil && d.kopplung != nil {
		alt = append(alt, d.kopplung.identitaet())
		d.kopplung = nil
		d.speichereKopplung()
		d.protokoll("entkoppelt", map[string]any{"grund": "in der Oberfläche getrennt"})
	}
	var k Konfig
	b, err := os.ReadFile(filepath.Join(d.daten, "konfig", "eebus.json"))
	if err == nil && json.Unmarshal(b, &k) == nil && k.SKI != d.konfig.SKI && (k.SKI == "" || gueltigeSKI(k.SKI)) {
		if d.konfig.SKI != "" {
			alt = append(alt, shipapi.NewServiceIdentity(d.konfig.SKI, "", ""))
		}
		neu, d.konfig.SKI = k.SKI, k.SKI
		d.protokoll("ski_eingetragen", map[string]any{"ski": k.SKI})
	}
	d.mu.Unlock()

	for _, i := range alt {
		s.UnregisterRemoteService(i)
	}
	if neu != "" {
		s.RegisterRemoteService(shipapi.NewServiceIdentity(neu, "", ""))
	}
}
