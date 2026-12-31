// emm-eebus: nimmt Grenzen nach EEBUS LPC entgegen und schreibt sie in eine Datei. Schaltet selbst nichts.
package main

import (
	"crypto/ecdsa"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"reflect"
	"sync"
	"syscall"
	"time"

	"github.com/enbility/eebus-go/api"
	"github.com/enbility/eebus-go/service"
	ucapi "github.com/enbility/eebus-go/usecases/api"
	cslpc "github.com/enbility/eebus-go/usecases/cs/lpc"
	shipapi "github.com/enbility/ship-go/api"
	"github.com/enbility/ship-go/cert"
	spineapi "github.com/enbility/spine-go/api"
	"github.com/enbility/spine-go/model"
)

type Konfig struct {
	An        bool    `json:"an"`
	Port      int     `json:"port"`
	SKI       string  `json:"ski_steuerbox"`
	FailsafeW float64 `json:"failsafe_w"`
	// Einspeisegrenze aus EMM; fehlt sie, wird LPP nicht angeboten.
	EinspeiseW     *float64 `json:"einspeise_w"`
	EinspeiseNennW float64  `json:"einspeise_nenn_w"`
}

type failsafeDatei struct {
	W      float64 `json:"failsafe_w"`
	DauerS float64 `json:"mindestdauer_s"`
}

type dienst struct {
	mu       sync.Mutex
	daten    string
	ordner   string // konfig/eebus: Zertifikat, Geheimnis, Kopplung
	konfig   Konfig
	kopplung *Kopplung
	online   map[string]bool
	lpc      ucapi.CsLPCInterface
	system   *System
	einsp    *einspeisung
	letzter  string
	stand    time.Time
}

func (d *dienst) protokoll(art string, werte map[string]any) {
	t := time.Now()
	werte["t"], werte["art"] = t.Format(time.RFC3339), art
	zeile, _ := json.Marshal(werte)
	f, err := os.OpenFile(filepath.Join(d.daten, "bericht", "eebus_lpc_"+t.Format("2006-01-02")+".jsonl"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o640)
	if err == nil {
		defer f.Close()
		_, err = f.Write(append(zeile, '\n'))
	}
	if err != nil {
		log.Println("Protokoll:", err)
	}
	log.Println(string(zeile))
}

const standardDaten, ramOrdner = "/mnt/emmdata/data", "/run/emm/status"

// Wo die Statusdatei liegt: beim echten Datenordner im Arbeitsspeicher (schont die SD-Karte), sonst unter bericht/.
func (d *dienst) statusPfad(name string) string {
	if filepath.ToSlash(filepath.Clean(d.daten)) == standardDaten {
		if s, err := os.Stat(ramOrdner); err == nil && s.IsDir() {
			return filepath.Join(ramOrdner, name)
		}
	}
	return filepath.Join(d.daten, "bericht", name)
}

// Schreibt den Status in den Arbeitsspeicher, auf die Karte nur, wenn sich außer dem Zeitstempel etwas geändert hat oder die Kopie dort eine Stunde alt ist.
// meldeLuecke braucht sie nach einem Neustart.
func (d *dienst) legeAb(name string, v map[string]any) error {
	ram, karte := d.statusPfad(name), filepath.Join(d.daten, "bericht", name)
	if ram == karte || schreibe(ram, v) != nil {
		return schreibe(karte, v)
	}
	if s, err := os.Stat(karte); err == nil && time.Since(s.ModTime()) < time.Hour && gleichOhneStand(karte, v) {
		return nil
	}
	return schreibe(karte, v)
}

func gleichOhneStand(pfad string, v map[string]any) bool {
	var alt, neu map[string]any
	a, err1 := os.ReadFile(pfad)
	b, err2 := json.Marshal(v)
	if err1 != nil || err2 != nil || json.Unmarshal(a, &alt) != nil || json.Unmarshal(b, &neu) != nil {
		return false
	}
	delete(alt, "stand")
	delete(neu, "stand")
	return reflect.DeepEqual(alt, neu)
}

// atomar schreiben: Verbraucher sehen nie eine halbe Datei
func schreibe(pfad string, v any) error {
	b, err := json.Marshal(v)
	if err != nil {
		return err
	}
	if err = os.WriteFile(pfad+".tmp", b, 0o640); err != nil {
		return err
	}
	return os.Rename(pfad+".tmp", pfad)
}

// status schreibt bei Änderung sofort, sonst alle 10 s. Aufrufer hält d.mu.
func (d *dienst) status(t time.Time) {
	var bis *float64
	if !d.system.bis.IsZero() {
		u := float64(d.system.bis.UnixMilli()) / 1000
		bis = &u
	}
	s := map[string]any{"version": 1, "zustand": d.system.Zustand, "grenze_w": d.system.Wirksam(), "gueltig_bis": bis, "failsafe_w": d.system.FailsafeW}
	inhalt, _ := json.Marshal(s)
	if string(inhalt) == d.letzter && t.Sub(d.stand) < 10*time.Second {
		return
	}
	s["stand"] = float64(t.UnixMilli()) / 1000
	if err := d.legeAb("eebus_lpc.json", s); err != nil {
		log.Println("Statusdatei:", err)
		return
	}
	if string(inhalt) != d.letzter {
		d.protokoll("zustand", map[string]any{"status": s})
	}
	d.letzter, d.stand = string(inhalt), t
}

func (d *dienst) ereignis(ski string, _ spineapi.DeviceRemoteInterface, _ spineapi.EntityRemoteInterface, ev api.EventType) {
	d.mu.Lock()
	defer d.mu.Unlock()
	t := time.Now()
	switch ev {
	case cslpc.DataUpdateHeartbeat:
		d.system.Heartbeat(t)
		log.Println("Heartbeat")
	case cslpc.LimitWriteApprovalRequired:
		// eebus-go meldet als Ereignis nur die regelmäßigen Heartbeats, nicht die erste Antwort nach dem Verbinden.
		// Kommt die Grenze vorher, zählt der gespeicherte Heartbeat.
		if d.erlaubt(ski) && d.lpc.IsHeartbeatWithinDuration() {
			d.system.Heartbeat(t)
		}
		for nr, g := range d.lpc.PendingConsumptionLimits() {
			ok := d.erlaubt(ski) && d.system.Schreiben(t, g.Value, g.IsActive, g.Duration)
			grund := ""
			if !ok {
				grund = "ohne Heartbeat, unbekannte Gegenstelle oder ungültiger Wert"
			}
			d.lpc.ApproveOrDenyConsumptionLimit(nr, ok, grund)
			d.protokoll("grenze", map[string]any{"wert_w": g.Value, "aktiv": g.IsActive, "dauer_s": g.Duration.Seconds(), "angenommen": ok})
		}
	case cslpc.ConfigurationWriteApprovalRequired:
		for nr := range d.lpc.PendingDeviceConfigurations() {
			d.lpc.ApproveOrDenyDeviceConfiguration(nr, d.erlaubt(ski), "")
			d.protokoll("einstellung", map[string]any{"angenommen": d.erlaubt(ski)})
		}
	case cslpc.DataUpdateFailsafeConsumptionActivePowerLimit, cslpc.DataUpdateFailsafeDurationMinimum:
		w, _, err1 := d.lpc.FailsafeConsumptionActivePowerLimit()
		dauer, _, err2 := d.lpc.FailsafeDurationMinimum()
		if err1 != nil || err2 != nil || !(w >= 0) {
			return
		}
		d.system.FailsafeW = w
		if err := schreibe(filepath.Join(d.daten, "konfig", "eebus", "failsafe.json"), failsafeDatei{w, dauer.Seconds()}); err != nil {
			log.Println("Failsafe speichern:", err)
		}
		d.protokoll("failsafe", map[string]any{"wert_w": w, "mindestdauer_s": dauer.Seconds()})
	}
	d.status(t)
}

// Fehlt die Datei, ist der Empfang aus.
func ladeKonfig(daten string) (Konfig, error) {
	k := Konfig{Port: 4712, FailsafeW: 4200}
	b, err := os.ReadFile(filepath.Join(daten, "konfig", "eebus.json"))
	if errors.Is(err, os.ErrNotExist) {
		return k, nil
	}
	if err == nil {
		err = json.Unmarshal(b, &k)
	}
	return k, err
}

// Ausgeschaltet meldet sich der Dienst trotzdem, damit die Oberfläche weiß, dass er läuft.
func (d *dienst) statusAus() {
	s := map[string]any{"version": 1, "zustand": "aus", "grenze_w": nil, "gueltig_bis": nil, "failsafe_w": 4200,
		"stand": float64(time.Now().UnixMilli()) / 1000}
	if err := d.legeAb("eebus_lpc.json", s); err != nil {
		log.Println("Statusdatei:", err)
	}
	s["failsafe_w"] = nil
	if err := d.legeAb("eebus_lpp.json", s); err != nil {
		log.Println("Statusdatei:", err)
	}
}

// Letzte Statusdatei von vor dem Start: War der Empfang an und ist seitdem Zeit vergangen, gehört das ins Protokoll.
func (d *dienst) meldeLuecke() {
	var s struct {
		Zustand string  `json:"zustand"`
		Stand   float64 `json:"stand"`
	}
	b, err := os.ReadFile(d.statusPfad("eebus_lpc.json"))
	if err != nil { // nach einem Neustart des Geräts ist der Arbeitsspeicher leer
		b, err = os.ReadFile(filepath.Join(d.daten, "bericht", "eebus_lpc.json"))
	}
	if err != nil || json.Unmarshal(b, &s) != nil {
		return
	}
	if von, ja := luecke(s.Zustand, s.Stand, time.Now()); ja {
		d.protokoll("luecke", map[string]any{"von": von.Format(time.RFC3339)})
	}
}

// warteBisAn öffnet nichts im Netz, solange der Empfang aus ist. false: Dienst soll enden.
func (d *dienst) warteBisAn(ende <-chan os.Signal) (Konfig, bool) {
	var zuletzt time.Time
	for {
		k, err := ladeKonfig(d.daten)
		if err != nil {
			log.Println("konfig/eebus.json:", err)
		} else if k.An {
			return k, true
		}
		if time.Since(zuletzt) >= 10*time.Second {
			d.statusAus()
			zuletzt = time.Now()
		}
		select {
		case <-ende:
			return k, false
		case <-time.After(time.Second):
		}
	}
}

// Geänderte Geräteliste: neuer Ersatzwert aus eebus.json, solange die Steuerbox keinen eigenen gesetzt hat. Aufrufer hält d.mu.
func (d *dienst) uebernimmErsatzwert() {
	k, err := ladeKonfig(d.daten)
	if err != nil || !(k.FailsafeW >= 0) || k.FailsafeW == d.system.FailsafeW {
		return
	}
	if _, err := os.Stat(filepath.Join(d.ordner, "failsafe.json")); !errors.Is(err, os.ErrNotExist) {
		return
	}
	d.system.FailsafeW = k.FailsafeW
	if err := d.lpc.SetFailsafeConsumptionActivePowerLimit(k.FailsafeW, true); err != nil {
		log.Println("Failsafe:", err)
	}
	d.protokoll("ersatzwert", map[string]any{"wert_w": k.FailsafeW})
}

// Zertifikat laden oder einmalig erzeugen. Es muss bleiben, sonst ändert sich die SKI und die Kopplung geht verloren.
func zertifikat(ordner string) (tls.Certificate, error) {
	c, k := filepath.Join(ordner, "cert.pem"), filepath.Join(ordner, "key.pem")
	if _, err := os.Stat(c); err == nil {
		return tls.LoadX509KeyPair(c, k)
	} else if !os.IsNotExist(err) {
		return tls.Certificate{}, err
	}
	z, err := cert.CreateCertificate("EMM", "EMM", "DE", "emm-eebus")
	if err != nil {
		return z, err
	}
	b, err := x509.MarshalECPrivateKey(z.PrivateKey.(*ecdsa.PrivateKey))
	if err != nil {
		return z, err
	}
	if err = os.WriteFile(k, pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: b}), 0o600); err != nil {
		return z, err
	}
	return z, os.WriteFile(c, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: z.Certificate[0]}), 0o644)
}

// api.ServiceReaderInterface
func (d *dienst) RemoteServiceConnected(_ api.ServiceInterface, id shipapi.ServiceIdentity) {
	d.merkeSKI(id)
	d.mu.Lock()
	defer d.mu.Unlock()
	d.online[id.SKI] = true
	d.protokoll("verbunden", map[string]any{"ski": id.SKI})
}
func (d *dienst) RemoteServiceDisconnected(_ api.ServiceInterface, id shipapi.ServiceIdentity) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if !d.online[id.SKI] { // abgewiesene Versuche melden sich immer wieder
		return
	}
	delete(d.online, id.SKI)
	d.protokoll("getrennt", map[string]any{"ski": id.SKI})
}
func (d *dienst) VisibleRemoteMdnsServicesUpdated(api.ServiceInterface, []shipapi.RemoteMdnsService) {
}
func (d *dienst) ServiceUpdated(id shipapi.ServiceIdentity) { d.merkeSKI(id) }
func (d *dienst) ServicePairingDetailUpdate(shipapi.ServiceIdentity, *shipapi.ConnectionStateDetail) {
}
func (d *dienst) AllowWaitingForTrust(shipapi.ServiceIdentity) bool { return false }

func main() {
	daten := flag.String("daten", "", "Datenordner von EMM")
	nurSKI := flag.Bool("ski", false, "nur die eigene SKI ausgeben (erzeugt bei Bedarf das Zertifikat)")
	flag.Parse()
	if *daten == "" {
		log.Fatal("-daten fehlt")
	}
	zOrdner := filepath.Join(*daten, "konfig", "eebus")
	for _, o := range []string{zOrdner, filepath.Join(*daten, "bericht")} {
		if err := os.MkdirAll(o, 0o750); err != nil {
			log.Fatal(err)
		}
	}
	z, err := zertifikat(zOrdner)
	if err != nil {
		log.Fatal(err)
	}
	if *nurSKI {
		x, err := x509.ParseCertificate(z.Certificate[0])
		if err != nil {
			log.Fatal(err)
		}
		ski, err := cert.SkiFromCertificate(x)
		if err != nil {
			log.Fatal(err)
		}
		fmt.Println(ski)
		return
	}

	ende := make(chan os.Signal, 1)
	signal.Notify(ende, os.Interrupt, syscall.SIGTERM)
	d := &dienst{daten: *daten, ordner: zOrdner, online: map[string]bool{}}
	d.protokoll("dienst_start", map[string]any{})
	d.meldeLuecke()
	k, ok := d.warteBisAn(ende)
	if !ok {
		d.protokoll("dienst_ende", map[string]any{})
		return
	}
	if k.SKI != "" && !gueltigeSKI(k.SKI) || !(k.FailsafeW >= 0) {
		log.Fatal("konfig/eebus.json: ski_steuerbox (40 Zeichen oder leer) oder failsafe_w ungültig")
	}
	fs := failsafeDatei{W: k.FailsafeW, DauerS: (2 * time.Hour).Seconds()}
	if b, err := os.ReadFile(filepath.Join(zOrdner, "failsafe.json")); err == nil {
		if err := json.Unmarshal(b, &fs); err != nil {
			log.Fatal("failsafe.json: ", err)
		}
	}

	d.konfig, d.system = k, NeuesSystem(time.Now(), fs.W)
	if d.kopplung, err = ladeKopplung(zOrdner); err != nil {
		log.Fatal("kopplung.json: ", err)
	}
	secret, err := geheimnis(zOrdner)
	if err != nil {
		log.Fatal("spsec: ", err)
	}
	serie, err := kennung(zOrdner, *daten)
	if err != nil {
		log.Fatal("kennung: ", err)
	}
	c, err := api.NewConfiguration("EMM", "EMM", "emm-eebus", serie,
		[]shipapi.DeviceCategoryType{shipapi.DeviceCategoryTypeEnergyManagementSystem},
		model.DeviceTypeTypeEnergyManagementSystem,
		[]model.EntityTypeType{model.EntityTypeTypeCEM},
		k.Port, z, 4*time.Second, shipapi.NewPairingConfig(shipapi.PairingModeListener, secret),
		ringpuffer{filepath.Join(zOrdner, "ringpuffer.json")})
	if err != nil {
		log.Fatal(err)
	}
	s := service.NewService(c, d)
	if err = s.Setup(); err != nil {
		log.Fatal(err)
	}
	d.lpc = cslpc.NewLPC(s.LocalDevice().EntityForType(model.EntityTypeTypeCEM), d.ereignis)
	if err = s.AddUseCase(d.lpc); err != nil {
		log.Fatal(err)
	}
	for _, err := range []error{
		d.lpc.SetConsumptionNominalMax(32000), // TODO: aus der Anlagenkonfiguration
		d.lpc.SetConsumptionLimit(ucapi.LoadLimit{Value: fs.W, IsChangeable: true}),
		d.lpc.SetFailsafeConsumptionActivePowerLimit(fs.W, true),
		d.lpc.SetFailsafeDurationMinimum(time.Duration(fs.DauerS*float64(time.Second)), true),
	} {
		if err != nil {
			log.Fatal(err)
		}
	}
	if k.EinspeiseW != nil && *k.EinspeiseW >= 0 {
		if err = d.einspeisungAnlegen(s.LocalDevice().EntityForType(model.EntityTypeTypeCEM), k); err == nil {
			if err = s.AddUseCase(d.einsp.lpp); err == nil {
				err = d.einspeisungWerte(k)
			}
		}
		if err != nil {
			log.Fatal("LPP: ", err)
		}
		d.mu.Lock()
		d.statusLPP(time.Now())
		d.mu.Unlock()
	}
	d.mu.Lock()
	d.status(time.Now()) // „init“ steht in der Datei, bevor die Verbindung möglich ist
	d.mu.Unlock()
	if k.SKI != "" {
		s.RegisterRemoteService(shipapi.NewServiceIdentity(k.SKI, "", ""))
	}
	if d.kopplung != nil {
		s.RegisterRemoteService(d.kopplung.identitaet())
	}
	if err = s.Start(); err != nil {
		log.Fatal(err)
	}
	defer s.Shutdown()
	text, err := s.QRCodeText()
	if err == nil {
		var ski string
		if x, e := x509.ParseCertificate(z.Certificate[0]); e == nil {
			ski, _ = cert.SkiFromCertificate(x)
		}
		err = schreibeQR(zOrdner, text, ski)
	}
	if err != nil {
		log.Println("QR-Code:", err)
	}

	d.protokoll("empfang_ein", map[string]any{"port": k.Port})
	takt := time.NewTicker(time.Second)
	for {
		select {
		case <-ende:
			d.protokoll("dienst_ende", map[string]any{})
			return
		case t := <-takt.C:
			// Ausschalten: Prozess beenden, systemd startet ihn neu und er wartet dann.
			if k, err := ladeKonfig(d.daten); err == nil && !k.An {
				d.protokoll("empfang_aus", map[string]any{})
				d.statusAus()
				d.protokoll("dienst_ende", map[string]any{"grund": "ausgeschaltet"})
				return
			}
			// LPP kommt oder geht nur über einen Neustart des Dienstes (systemd).
			if nk, err := ladeKonfig(d.daten); err == nil && (nk.EinspeiseW == nil) != (d.einsp == nil) {
				d.protokoll("dienst_ende", map[string]any{"grund": "Einspeisegrenze neu eingetragen oder entfernt"})
				return
			}
			d.pruefeAuftraege(s)
			d.mu.Lock()
			d.uebernimmErsatzwert()
			if d.system.Takt(t) {
				_ = d.lpc.SetConsumptionLimit(ucapi.LoadLimit{Value: d.system.FailsafeW, IsChangeable: true})
			}
			d.status(t)
			d.einspeisungTakt(t)
			d.mu.Unlock()
		}
	}
}
