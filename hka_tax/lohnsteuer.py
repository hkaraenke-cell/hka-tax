"""Lohnsteuer, Solidaritätszuschlag und Bemessungsgrundlage Kirchensteuer 2026.

Umsetzung des amtlichen Programmablaufplans (PAP) 2026 des BMF vom 12.11.2025 für
laufenden Arbeitslohn. Rechenweg, Konstanten und Rundungen folgen dem PAP; Teile, die
dieses Programm nicht braucht, fehlen bewusst:

  - keine Versorgungsbezüge und kein Altersentlastungsbetrag (über 64-Jährige),
  - keine sonstigen Bezüge (Einmalzahlungen wie Weihnachtsgeld, Boni),
  - kein Faktorverfahren (Steuerklasse IV mit Faktor).

ANNAHME: Ein Lohnprofi sollte die Ergebnisse vor dem echten Einsatz mit einem
zertifizierten Lohnprogramm oder dem BMF-Rechner abgleichen.
"""

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal

D = Decimal
_0 = D(0)

# MPARA 2026
BBGRVALV = D(101400)      # Beitragsbemessungsgrenze RV/ALV (Jahr)
BBGKVPV = D(69750)        # Beitragsbemessungsgrenze KV/PV (Jahr)
AVSATZAN = D("0.013")
RVSATZAN = D("0.093")
W1STKL5, W2STKL5, W3STKL5 = D(14071), D(34939), D(222260)
GFB = D(12348)            # Grundfreibetrag
SOLZFREI = D(20350)       # Freigrenze Solidaritätszuschlag


def _ab(x: Decimal, stellen: int = 0) -> Decimal:
    return x.quantize(D(1).scaleb(-stellen), rounding=ROUND_DOWN)


def _auf(x: Decimal, stellen: int = 0) -> Decimal:
    return x.quantize(D(1).scaleb(-stellen), rounding=ROUND_UP)


@dataclass
class LStEingabe:
    re4_cent: int                 # steuerpflichtiger Monatslohn in Cent
    stkl: int = 1                 # Steuerklasse 1–6
    zkf: Decimal = _0             # Zahl der Kinderfreibeträge (0,5er-Schritte)
    r: int = 0                    # 1 = kirchensteuerpflichtig
    krv: int = 0                  # 1 = nicht in der gesetzlichen Rentenversicherung
    alv: int = 0                  # 1 = nicht in der Arbeitslosenversicherung
    pkv: int = 0                  # 1 = privat kranken- und pflegeversichert
    kvz: Decimal = _0             # kassenindividueller Zusatzbeitrag in Prozent, z. B. 2.9
    pvs: int = 0                  # 1 = Beschäftigung in Sachsen
    pvz: int = 0                  # 1 = Zuschlag für Kinderlose
    pva: Decimal = _0             # Zahl der Beitragsabschläge PV (Kinder 2 bis 5 unter 25)
    pkpv_cent: int = 0            # PKV: monatlicher Basis-KV/PV-Beitrag
    pkpvagz_cent: int = 0         # PKV: steuerfreier Arbeitgeberzuschuss monatlich
    lzzfreib_cent: int = 0        # monatlicher Freibetrag laut ELStAM
    lzzhinzu_cent: int = 0        # monatlicher Hinzurechnungsbetrag laut ELStAM


@dataclass
class LStErgebnis:
    lst_cent: int     # Lohnsteuer im Monat
    solz_cent: int    # Solidaritätszuschlag im Monat
    bk_cent: int      # Bemessungsgrundlage Kirchensteuer im Monat
    vsp: Decimal      # Vorsorgepauschale (Jahr, Euro) zur Info


class _PAP:
    """Monatliche Berechnung (LZZ = 2) nach PAP 2026."""

    def __init__(self, e: LStEingabe):
        self.e = e
        self.STKL = e.stkl
        self.ZKF = D(e.zkf)
        self.KVSATZAN = D(e.kvz) / 2 / 100 + D("0.07")
        pv = D("0.023") if e.pvs == 1 else D("0.018")
        self.PVSATZAN = pv + D("0.006") if e.pvz == 1 else pv - D(e.pva) * D("0.0025")
        self.EFA = self.SAP = _0

    # MRE4JL / MRE4 / MRE4ABZ (ohne Versorgungsbezüge, ohne Altersentlastungsbetrag)
    def mre4(self):
        e = self.e
        self.ZRE4J = _ab(D(e.re4_cent) * 12 / 100, 2)
        self.JLFREIB = _ab(D(e.lzzfreib_cent) * 12 / 100, 2)
        self.JLHINZU = _ab(D(e.lzzhinzu_cent) * 12 / 100, 2)
        self.mre4abz()

    def mre4abz(self):
        self.ZRE4 = max(_0, _ab(self.ZRE4J - self.JLFREIB + self.JLHINZU, 2))
        self.ZRE4VP = self.ZRE4J

    def mztabfb(self):
        self.ANP = _0
        if self.STKL < 6 and self.ZRE4 > 0:
            self.ANP = _auf(self.ZRE4) if self.ZRE4 < 1230 else D(1230)
        self.KZTAB = 1
        kfb_voll, kfb_halb = D(9756), D(4878)
        if self.STKL in (1, 2, 3):
            self.SAP = D(36)
            self.KFB = _ab(self.ZKF * kfb_voll)
            if self.STKL == 2:
                self.EFA = D(4260)
            if self.STKL == 3:
                self.KZTAB = 2
        elif self.STKL == 4:
            self.SAP = D(36)
            self.KFB = _ab(self.ZKF * kfb_halb)
        elif self.STKL == 5:
            self.SAP = D(36)
            self.KFB = _0
        else:
            self.KFB = _0
        self.ZTABFB = _ab(self.EFA + self.ANP + self.SAP, 2)

    def mlstjahr(self):
        self.upevp()
        self.ZVE = self.ZRE4 - self.ZTABFB - self.VSP
        self.upmlst()

    def upmlst(self):
        if self.ZVE < 1:
            self.ZVE = _0
            self.X = _0
        else:
            self.X = _ab(self.ZVE / self.KZTAB)
        if self.STKL < 5:
            self.uptab26()
        else:
            self.mst5_6()

    # Vorsorgepauschale
    def upevp(self):
        if self.e.krv == 1:
            self.VSPR = _0
        else:
            self.VSPR = _ab(min(self.ZRE4VP, BBGRVALV) * RVSATZAN, 2)
        self.mvspkvpv()
        if self.e.alv != 1 and self.STKL != 6:
            self.mvsphb()

    def mvspkvpv(self):
        zre4vpr = min(self.ZRE4VP, BBGKVPV)
        if self.e.pkv > 0:
            if self.STKL == 6:
                self.VSPKVPV = _0
            else:
                agz = _ab(D(self.e.pkpvagz_cent) * 12 / 100, 2)
                self.VSPKVPV = max(_0, _ab(D(self.e.pkpv_cent) * 12 / 100, 2) - agz)
        else:
            self.VSPKVPV = _ab(zre4vpr * (self.KVSATZAN + self.PVSATZAN), 2)
        self.VSP = _auf(self.VSPKVPV + self.VSPR)

    def mvsphb(self):
        vspalv = _ab(AVSATZAN * min(self.ZRE4VP, BBGRVALV), 2)
        vsphb = min(D(1900), _ab(vspalv + self.VSPKVPV, 2))
        vspn = _auf(self.VSPR + vsphb)
        if vspn > self.VSP:
            self.VSP = vspn

    def mst5_6(self):
        zzx = self.X
        if zzx > W2STKL5:
            self.ZX = W2STKL5
            self.up5_6()
            if zzx > W3STKL5:
                self.ST = _ab(self.ST + (W3STKL5 - W2STKL5) * D("0.42"))
                self.ST = _ab(self.ST + (zzx - W3STKL5) * D("0.45"))
            else:
                self.ST = _ab(self.ST + (zzx - W2STKL5) * D("0.42"))
        else:
            self.ZX = zzx
            self.up5_6()
            if zzx > W1STKL5:
                vergl = self.ST
                self.ZX = W1STKL5
                self.up5_6()
                hoch = _ab(self.ST + (zzx - W1STKL5) * D("0.42"))
                self.ST = hoch if hoch < vergl else vergl

    def up5_6(self):
        self.X = _ab(self.ZX * D("1.25"))
        self.uptab26()
        st1 = self.ST
        self.X = _ab(self.ZX * D("0.75"))
        self.uptab26()
        st2 = self.ST
        diff = (st1 - st2) * 2
        mist = _ab(self.ZX * D("0.14"))
        self.ST = mist if mist > diff else diff

    def uptab26(self):
        x = self.X
        if x < GFB + 1:
            st = _0
        elif x < 17800:
            y = _ab((x - GFB) / 10000, 6)
            st = _ab((y * D("914.51") + 1400) * y)
        elif x < 69879:
            y = _ab((x - 17799) / 10000, 6)
            st = _ab((y * D("173.1") + 2397) * y + D("1034.87"))
        elif x < 277826:
            st = _ab(x * D("0.42") - D("11135.63"))
        else:
            st = _ab(x * D("0.45") - D("19470.38"))
        self.ST = st * self.KZTAB

    @staticmethod
    def anteil(jw: Decimal) -> Decimal:
        return _ab(jw / 12)

    def berechnen(self) -> LStErgebnis:
        self.mre4()
        self.mztabfb()
        self.mlstjahr()
        lstjahr = _ab(self.ST)
        lstlzz = self.anteil(lstjahr * 100)
        vsp = self.VSP
        if self.ZKF > 0:
            self.ZTABFB += self.KFB
            self.mre4abz()
            self.mlstjahr()
            jbmg = _ab(self.ST)
        else:
            jbmg = lstjahr
        # MSOLZ
        solzfrei = SOLZFREI * self.KZTAB
        solz = _0
        if jbmg > solzfrei:
            solzj = _ab(jbmg * D("5.5") / 100, 2)
            solzmin = _ab((jbmg - solzfrei) * D("11.9") / 100, 2)
            solzj = min(solzj, solzmin)
            solz = self.anteil(_ab(solzj * 100))
        bk = self.anteil(jbmg * 100) if self.e.r > 0 else _0
        return LStErgebnis(int(lstlzz), int(solz), int(bk), vsp)


def berechnen(e: LStEingabe) -> LStErgebnis:
    if not 1 <= e.stkl <= 6:
        raise ValueError("Steuerklasse muss zwischen 1 und 6 liegen.")
    return _PAP(e).berechnen()
