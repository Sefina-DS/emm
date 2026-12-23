package main

import (
	"testing"
	"time"
)

var t0 = time.Unix(1000, 0)

func nach(s int) time.Time { return t0.Add(time.Duration(s) * time.Second) }

func gefuehrt(dauer time.Duration) *System {
	s := NeuesSystem(t0, 4200)
	s.Heartbeat(nach(1))
	s.Schreiben(nach(2), 5000, true, dauer)
	return s
}

func pruefe(t *testing.T, s *System, sek int, zustand string, grenze float64) {
	t.Helper()
	s.Takt(nach(sek))
	g := -1.0
	if w := s.Wirksam(); w != nil {
		g = *w
	}
	if s.Zustand != zustand || g != grenze {
		t.Fatalf("bei %d s: %s %v, erwartet %s %v", sek, s.Zustand, g, zustand, grenze)
	}
}

func TestStart(t *testing.T) {
	s := NeuesSystem(t0, 4200)
	if s.Schreiben(nach(1), 5000, true, 0) {
		t.Fatal("ohne Heartbeat angenommen")
	}
	pruefe(t, s, 10, zInit, 4200)
	pruefe(t, s, 120, zAutonom, -1)
}

func TestAblauf(t *testing.T) {
	s := gefuehrt(time.Minute)
	pruefe(t, s, 61, zGefuehrt, 5000)
	pruefe(t, s, 62, zGefuehrt, -1)
}

func TestHeartbeatWeg(t *testing.T) {
	s := gefuehrt(0)
	pruefe(t, s, 121, zGefuehrt, 5000)
	pruefe(t, s, 122, zFailsafe, 4200)
	pruefe(t, s, 100000, zFailsafe, 4200)
}

func TestRueckkehr(t *testing.T) {
	s := gefuehrt(0)
	s.Takt(nach(200))
	for sek := 300; sek <= 420; sek += 60 {
		s.Heartbeat(nach(sek))
	}
	pruefe(t, s, 420, zAutonom, -1)
}

func TestVorgabeEinspeisung(t *testing.T) {
	if w, ok := vorgabeW(-7000); !ok || w != 7000 {
		t.Fatal("negativ ist gültig", w, ok)
	}
	if _, ok := vorgabeW(100); ok {
		t.Fatal("positiv muss abgelehnt werden")
	}
}

func TestLuecke(t *testing.T) {
	jetzt := time.Unix(1000, 0)
	if von, ja := luecke("gefuehrt", 900, jetzt); !ja || von.Unix() != 900 {
		t.Fatal("Ausfall nicht erkannt")
	}
	for _, f := range []struct {
		z string
		s float64
	}{{"aus", 100}, {"", 100}, {"gefuehrt", 990}, {"gefuehrt", 0}} {
		if _, ja := luecke(f.z, f.s, jetzt); ja {
			t.Fatal("falsche Lücke", f)
		}
	}
}
