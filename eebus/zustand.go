// Zustände des steuerbaren Systems (LPC). Entspricht versuch/lpc_zustand.py; Fristen noch gegen die Spezifikation zu prüfen.
package main

import "time"

const (
	heartbeatAusfall = 120 * time.Second
	initFrist        = 120 * time.Second
)

const (
	zInit     = "init"
	zGefuehrt = "gefuehrt"
	zFailsafe = "failsafe"
	zAutonom  = "autonom"
)

type System struct {
	Zustand      string
	FailsafeW    float64
	seit         time.Time
	heartbeat    time.Time
	heartbeatNeu time.Time // erster Heartbeat nach einem Ausfall
	grenze       *float64
	bis          time.Time // Null = ohne Ablauf
}

func NeuesSystem(t time.Time, failsafeW float64) *System {
	return &System{Zustand: zInit, FailsafeW: failsafeW, seit: t}
}

func (s *System) heartbeatDa(t time.Time) bool {
	return !s.heartbeat.IsZero() && t.Sub(s.heartbeat) <= heartbeatAusfall
}

func (s *System) wechsel(z string, t time.Time) { s.Zustand, s.seit = z, t }

func (s *System) Heartbeat(t time.Time) {
	s.Takt(t)
	if s.Zustand == zFailsafe && s.heartbeatNeu.IsZero() {
		s.heartbeatNeu = t
	}
	s.heartbeat = t
}

// Schreiben übernimmt eine Grenze der Steuerbox. false = ablehnen.
func (s *System) Schreiben(t time.Time, wertW float64, aktiv bool, dauer time.Duration) bool {
	s.Takt(t)
	if !s.heartbeatDa(t) || !(wertW >= 0) {
		return false
	}
	s.grenze, s.bis = nil, time.Time{}
	if aktiv {
		w := wertW
		s.grenze = &w
		if dauer > 0 {
			s.bis = t.Add(dauer)
		}
	}
	s.wechsel(zGefuehrt, t)
	return true
}

// Takt wendet Fristen an. true = eine Grenze der Steuerbox ist gerade abgelaufen.
func (s *System) Takt(t time.Time) (abgelaufen bool) {
	if !s.bis.IsZero() && !t.Before(s.bis) {
		s.grenze, s.bis, abgelaufen = nil, time.Time{}, true
	}
	switch {
	case s.Zustand == zGefuehrt && !s.heartbeatDa(t):
		s.wechsel(zFailsafe, t)
		s.heartbeatNeu = time.Time{}
		s.grenze, s.bis = nil, time.Time{}
	case s.Zustand == zInit && t.Sub(s.seit) >= initFrist:
		s.wechsel(zAutonom, t)
	case s.Zustand == zFailsafe && !s.heartbeatNeu.IsZero():
		if !s.heartbeatDa(t) {
			s.heartbeatNeu = time.Time{}
		} else if t.Sub(s.heartbeatNeu) >= initFrist {
			s.wechsel(zAutonom, t)
		}
	}
	return abgelaufen
}

// Wirksam liefert die geltende Grenze in Watt, nil = unbegrenzt.
func (s *System) Wirksam() *float64 {
	switch s.Zustand {
	case zInit, zFailsafe:
		w := s.FailsafeW
		return &w
	case zGefuehrt:
		return s.grenze
	}
	return nil
}

// luecke: Der Dienst war bei eingeschaltetem Empfang nicht da (Stromausfall, Absturz, Neustart). stand: letzte Meldung in Unixsekunden.
func luecke(zustand string, stand float64, jetzt time.Time) (von time.Time, ja bool) {
	if zustand == "" || zustand == "aus" || !(stand > 0) {
		return time.Time{}, false
	}
	von = time.Unix(int64(stand), 0)
	return von, jetzt.Sub(von) > 30*time.Second
}
