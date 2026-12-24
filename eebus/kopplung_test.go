package main

import (
	"os"
	"path/filepath"
	"testing"

	shipapi "github.com/enbility/ship-go/api"
)

type falscherKoppler struct{ neu, alt []string }

func (f *falscherKoppler) RegisterRemoteService(i shipapi.ServiceIdentity) {
	f.neu = append(f.neu, i.SKI)
}
func (f *falscherKoppler) UnregisterRemoteService(i shipapi.ServiceIdentity) {
	f.alt = append(f.alt, i.SKI)
}

func testDienst(t *testing.T) *dienst {
	d := t.TempDir()
	o := filepath.Join(d, "konfig", "eebus")
	for _, p := range []string{o, filepath.Join(d, "bericht")} {
		if err := os.MkdirAll(p, 0o750); err != nil {
			t.Fatal(err)
		}
	}
	return &dienst{daten: d, ordner: o}
}

const ski1, ski2 = "1111111111111111111111111111111111111111", "2222222222222222222222222222222222222222"

func TestKopplungPerQRUndTrennen(t *testing.T) {
	d := testDienst(t)
	if d.erlaubt("") || d.erlaubt(ski1) {
		t.Fatal("ohne Kopplung darf niemand schreiben")
	}
	d.ServiceAutoTrusted(nil, shipapi.ServiceIdentity{Fingerprint: "AB12", ShipID: "box"})
	d.merkeSKI(shipapi.ServiceIdentity{SKI: ski2, Fingerprint: "FFFF"})
	if d.erlaubt(ski2) {
		t.Fatal("fremdes Zertifikat übernommen")
	}
	d.merkeSKI(shipapi.ServiceIdentity{SKI: ski1, Fingerprint: "ab12"})
	k, err := ladeKopplung(d.ordner)
	if err != nil || k == nil || k.SKI != ski1 || !d.erlaubt(ski1) {
		t.Fatal("Kopplung nicht gespeichert", k, err)
	}
	if err := os.WriteFile(filepath.Join(d.ordner, "trennen"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	f := &falscherKoppler{}
	d.pruefeAuftraege(f)
	k, _ = ladeKopplung(d.ordner)
	if k != nil || d.erlaubt(ski1) || len(f.alt) != 1 || f.alt[0] != ski1 {
		t.Fatal("nicht getrennt", k, f.alt)
	}
}

func TestSKIEintragen(t *testing.T) {
	d := testDienst(t)
	f := &falscherKoppler{}
	setze := func(s string) {
		if err := os.WriteFile(filepath.Join(d.daten, "konfig", "eebus.json"), []byte(`{"an":true,"ski_steuerbox":"`+s+`"}`), 0o600); err != nil {
			t.Fatal(err)
		}
		d.pruefeAuftraege(f)
	}
	setze("kaputt")
	setze(ski1)
	setze(ski1)
	setze(ski2)
	setze("")
	if d.erlaubt(ski2) || len(f.neu) != 2 || len(f.alt) != 2 {
		t.Fatal(f.neu, f.alt)
	}
}

func TestGeheimnisBleibtUndQR(t *testing.T) {
	d := testDienst(t)
	a, err := geheimnis(d.ordner)
	b, err2 := geheimnis(d.ordner)
	if err != nil || err2 != nil || len(a) != 16 || !a.Equal(b) {
		t.Fatal(err, err2)
	}
	if err := schreibeQR(d.ordner, "SHIP;SKI:x;ENDSHIP;", ski1); err != nil {
		t.Fatal(err)
	}
	r := ringpuffer{filepath.Join(d.ordner, "ringpuffer.json")}
	if e, n, err := r.LoadRingBuffer(); e != nil || n != 0 || err != nil {
		t.Fatal(e, n, err)
	}
	if err := r.SaveRingBuffer([]shipapi.DigestEntry{{Digest: "x"}, {}}, 1); err != nil {
		t.Fatal(err)
	}
	if e, n, err := r.LoadRingBuffer(); len(e) != 2 || e[0].Digest != "x" || n != 1 || err != nil {
		t.Fatal(e, n, err)
	}
}

func TestKennungBleibtUndIstJeInstallationAnders(t *testing.T) {
	daten := t.TempDir()
	a, b := t.TempDir(), t.TempDir()
	erste, err := kennung(a, daten)
	if err != nil || len(erste) != 16 {
		t.Fatal(erste, err)
	}
	if err = os.MkdirAll(filepath.Join(daten, "konfig"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(daten, "konfig", "stammdaten.json"), []byte(`{"anlage":"Test"}`), 0o640); err != nil {
		t.Fatal(err)
	}
	if wieder, err := kennung(a, daten); err != nil || wieder != erste {
		t.Fatal("geändert nach neuen Stammdaten", wieder, err)
	}
	if andere, err := kennung(b, daten); err != nil || andere == erste {
		t.Fatal("zweite Installation gleich", andere, err)
	}
	if err = os.WriteFile(filepath.Join(a, "kennung"), []byte("kaputt"), 0o640); err != nil {
		t.Fatal(err)
	}
	if _, err = kennung(a, daten); err == nil {
		t.Fatal("kaputte Kennung angenommen")
	}
}
