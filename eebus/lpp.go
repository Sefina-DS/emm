// Einspeisebegrenzung nach EEBUS LPP. Nur eingerichtet, wenn in EMM eine Einspeisegrenze eingetragen ist: Sie ist der Ersatzwert.
// Auf der Leitung sind Einspeisewerte <= 0, in den Dateien stehen sie als positive Watt.
package main

import (
	"encoding/json"
	"errors"
	"log"
	"math"
	"os"
	"path/filepath"
	"time"

	"github.com/enbility/eebus-go/api"
	ucapi "github.com/enbility/eebus-go/usecases/api"
	cslpp "github.com/enbility/eebus-go/usecases/cs/lpp"
	spineapi "github.com/enbility/spine-go/api"
)

type einspeisung struct {
	lpp     ucapi.CsLPPInterface
	system  *System
	letzter string
	stand   time.Time
}

// vorgabeW: Wert von der Leitung als positive Watt; false = ungültig (positiv oder keine Zahl).
func vorgabeW(wert float64) (float64, bool) {
	if !(wert <= 0) {
		return 0, false
	}
	return math.Abs(wert), true
}

func (d *dienst) einspeisungAnlegen(entity spineapi.EntityLocalInterface, k Konfig) error {
	fs := failsafeDatei{W: *k.EinspeiseW, DauerS: (2 * time.Hour).Seconds()}
	if b, err := os.ReadFile(filepath.Join(d.ordner, "failsafe_lpp.json")); err == nil {
		if err := json.Unmarshal(b, &fs); err != nil {
			return err
		}
	}
	d.einsp = &einspeisung{system: NeuesSystem(time.Now(), fs.W), lpp: cslpp.NewLPP(entity, d.ereignisLPP)}
	return nil
}

func (d *dienst) einspeisungWerte(k Konfig) error {
	l, fs := d.einsp.lpp, d.einsp.system.FailsafeW
	nenn := math.Max(k.EinspeiseNennW, fs)
	for _, err := range []error{
		l.SetProductionNominalMax(nenn),
		l.SetProductionLimit(ucapi.LoadLimit{Value: -fs, IsChangeable: true}),
		l.SetFailsafeProductionActivePowerLimit(-fs, true),
		l.SetFailsafeDurationMinimum(2*time.Hour, true),
	} {
		if err != nil {
			return err
		}
	}
	return nil
}

// Aufrufer hält d.mu.
func (d *dienst) statusLPP(t time.Time) {
	e := d.einsp
	var bis *float64
	if !e.system.bis.IsZero() {
		u := float64(e.system.bis.UnixMilli()) / 1000
		bis = &u
	}
	s := map[string]any{"version": 1, "zustand": e.system.Zustand, "grenze_w": e.system.Wirksam(), "gueltig_bis": bis, "failsafe_w": e.system.FailsafeW}
	inhalt, _ := json.Marshal(s)
	if string(inhalt) == e.letzter && t.Sub(e.stand) < 10*time.Second {
		return
	}
	s["stand"] = float64(t.UnixMilli()) / 1000
	if err := schreibe(filepath.Join(d.daten, "bericht", "eebus_lpp.json"), s); err != nil {
		log.Println("Statusdatei:", err)
		return
	}
	if string(inhalt) != e.letzter {
		d.protokoll("zustand_einspeisung", map[string]any{"status": s})
	}
	e.letzter, e.stand = string(inhalt), t
}

func (d *dienst) ereignisLPP(ski string, _ spineapi.DeviceRemoteInterface, _ spineapi.EntityRemoteInterface, ev api.EventType) {
	d.mu.Lock()
	defer d.mu.Unlock()
	e, t := d.einsp, time.Now()
	switch ev {
	case cslpp.DataUpdateHeartbeat:
		e.system.Heartbeat(t)
	case cslpp.LimitWriteApprovalRequired:
		if d.erlaubt(ski) && e.lpp.IsHeartbeatWithinDuration() {
			e.system.Heartbeat(t)
		}
		for nr, g := range e.lpp.PendingProductionLimits() {
			w, gueltig := vorgabeW(g.Value)
			ok := gueltig && d.erlaubt(ski) && e.system.Schreiben(t, w, g.IsActive, g.Duration)
			grund := ""
			if !ok {
				grund = "ohne Heartbeat, unbekannte Gegenstelle oder ungültiger Wert"
			}
			e.lpp.ApproveOrDenyProductionLimit(nr, ok, grund)
			d.protokoll("einspeisegrenze", map[string]any{"wert_w": math.Abs(g.Value), "aktiv": g.IsActive, "dauer_s": g.Duration.Seconds(), "angenommen": ok})
		}
	case cslpp.ConfigurationWriteApprovalRequired:
		for nr := range e.lpp.PendingDeviceConfigurations() {
			e.lpp.ApproveOrDenyDeviceConfiguration(nr, d.erlaubt(ski), "")
		}
	case cslpp.DataUpdateFailsafeProductionActivePowerLimit, cslpp.DataUpdateFailsafeDurationMinimum:
		w, _, err1 := e.lpp.FailsafeProductionActivePowerLimit()
		dauer, _, err2 := e.lpp.FailsafeDurationMinimum()
		if err1 != nil || err2 != nil || math.IsNaN(w) {
			return
		}
		e.system.FailsafeW = math.Abs(w)
		if err := schreibe(filepath.Join(d.ordner, "failsafe_lpp.json"), failsafeDatei{math.Abs(w), dauer.Seconds()}); err != nil {
			log.Println("Failsafe speichern:", err)
		}
		d.protokoll("failsafe_einspeisung", map[string]any{"wert_w": math.Abs(w), "mindestdauer_s": dauer.Seconds()})
	}
	d.statusLPP(t)
}

// Sekundentakt. Aufrufer hält d.mu. Geänderte Grenze in EMM = neuer Ersatzwert, solange die Steuerbox keinen eigenen gesetzt hat.
func (d *dienst) einspeisungTakt(t time.Time) {
	if d.einsp == nil {
		return
	}
	e := d.einsp
	if k, err := ladeKonfig(d.daten); err == nil && k.EinspeiseW != nil && *k.EinspeiseW >= 0 && *k.EinspeiseW != e.system.FailsafeW {
		if _, err := os.Stat(filepath.Join(d.ordner, "failsafe_lpp.json")); errors.Is(err, os.ErrNotExist) {
			e.system.FailsafeW = *k.EinspeiseW
			if err := e.lpp.SetFailsafeProductionActivePowerLimit(-*k.EinspeiseW, true); err != nil {
				log.Println("Failsafe:", err)
			}
		}
	}
	if e.system.Takt(t) {
		_ = e.lpp.SetProductionLimit(ucapi.LoadLimit{Value: -e.system.FailsafeW, IsChangeable: true})
	}
	d.statusLPP(t)
}
