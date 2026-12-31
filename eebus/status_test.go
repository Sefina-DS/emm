package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestGleichOhneStand(t *testing.T) {
	p := filepath.Join(t.TempDir(), "s.json")
	if gleichOhneStand(p, map[string]any{"zustand": "aus"}) {
		t.Fatal("fehlende Datei gilt als gleich")
	}
	if err := os.WriteFile(p, []byte(`{"zustand":"aus","grenze_w":null,"failsafe_w":4200,"stand":1}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if !gleichOhneStand(p, map[string]any{"zustand": "aus", "grenze_w": nil, "failsafe_w": 4200, "stand": 99.5}) {
		t.Fatal("nur der Zeitstempel ist anders")
	}
	if gleichOhneStand(p, map[string]any{"zustand": "failsafe", "grenze_w": nil, "failsafe_w": 4200, "stand": 1}) {
		t.Fatal("geänderter Zustand gilt als gleich")
	}
}
