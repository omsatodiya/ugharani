"""What volunteers read on the recording page (/record.html), and what the scorer expects back.

Each prompt is a line a dealer might say on a payment call. What matters is checked separately:
- `amounts`: rupees the line names, as our reader must get them from the transcript
- `dated`: the line names a date; the transcript must give the same span (`dates.spans`, from
  the day it was recorded, since "પરમ દિવસે" depends on the day)
- `names`: words that must come through (people, firms, cities, payment words)
- `digits`: a digit string that must come through whole (a UTR, a cheque number)

Every name, firm, amount and number here is made up: no real account or payment identifier.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Prompt:
    id: str
    text: str
    kind: str  # amount, date, name, mode, digits, hindi, mixed
    amounts: tuple[int, ...] = ()
    dated: bool = False
    names: tuple[str, ...] = ()
    digits: str = ""
    lang: str = "gu"  # gu or hi (Hindi, written in Gujarati script as Gnani's gu-IN writes it)
    tags: tuple[str, ...] = field(default=())


PROMPTS: list[Prompt] = [
    # ---- amounts: the fractions and the big round numbers traders say ----
    Prompt("a01", "સાડા ત્રણ લાખ બાકી છે, ખબર છે.", "amount", amounts=(350000,)),
    Prompt("a02", "પોણા બે લાખ આ અઠવાડિયે મોકલી દઈશ.", "amount", amounts=(175000,), dated=True),
    Prompt("a03", "સવા લાખનું પેમેન્ટ થઈ જશે.", "amount", amounts=(125000,)),
    Prompt("a04", "દોઢ લાખ તો મેં ગયા મહિને આપી દીધા.", "amount", amounts=(150000,)),
    Prompt("a05", "અઢી લાખ બાકી છે ને?", "amount", amounts=(250000,)),
    Prompt("a06", "પંચોતેર હજાર કાલે RTGS કરું છું.", "amount", amounts=(75000,), dated=True, names=("RTGS",)),
    Prompt("a07", "બાર હજાર પાંચસો રૂપિયાનું બિલ ખોટું છે.", "amount", amounts=(12500,)),
    Prompt("a08", "એક લાખ વીસ હજાર પૂરા આપી દઈશ.", "amount", amounts=(120000,)),
    Prompt("a09", "અત્યારે પચાસ હજાર, બાકીના પછી.", "amount", amounts=(50000,)),
    Prompt("a10", "સાડા સાત હજાર તો ભાડાના કાપી લીધા છે.", "amount", amounts=(7500,)),
    Prompt("a11", "નવ્વાણું હજાર નવસો નવ્વાણું.", "amount", amounts=(99999,)),
    Prompt("a12", "બે લાખ પંદર હજારનો ચેક આપ્યો છે.", "amount", amounts=(215000,), names=("ચેક",)),
    Prompt("a13", "ચાલીસ હજાર શુક્રવારે અને બાકીના પંદર તારીખે.", "amount", amounts=(40000,), dated=True),
    Prompt("a14", "ત્રણ લાખ સાઈઠ હજાર ટોટલ થાય છે.", "amount", amounts=(360000,)),
    Prompt("a15", "અડધા હમણાં મોકલું છું, અડધા દિવાળી પછી.", "amount", dated=True),
    # ---- dates ----
    Prompt("d01", "પરમ દિવસે પેમેન્ટ થઈ જશે.", "date", dated=True),
    Prompt("d02", "આવતા ગુરુવારે આપી દઈશ.", "date", dated=True),
    Prompt("d03", "પંદર તારીખે પાક્કું.", "date", dated=True),
    Prompt("d04", "પાંચમી ડિસેમ્બરે ચેક જમા થશે.", "date", dated=True, names=("ચેક",)),
    Prompt("d05", "આવતા અઠવાડિયે જોઈ લઉં છું.", "date", dated=True),
    Prompt("d06", "મહિનાના અંતે બધું ક્લિયર કરી દઈશ.", "date", dated=True),
    Prompt("d07", "દસ દિવસમાં થઈ જશે, ચિંતા ન કરો.", "date", dated=True),
    Prompt("d08", "કાલે સવારે અગિયાર વાગ્યે ફોન કરજો.", "date", dated=True),
    Prompt("d09", "બાવીસ તારીખ સુધીમાં મોકલી દઈશ.", "date", dated=True),
    Prompt("d10", "લાભ પાંચમ પછી ધંધો ચાલુ થાય ત્યારે.", "date", dated=True),
    # ---- names, firms, cities ----
    Prompt("n01", "હું રમેશભાઈ પટેલ બોલું છું, પટેલ ટ્રેડર્સ, ગોંડલથી.", "name",
           names=("રમેશભાઈ", "પટેલ", "ગોંડલ")),
    Prompt("n02", "મારું નામ સુરેશ સોલંકી, જય અંબે હાર્ડવેર, જેતપુર.", "name", names=("સુરેશ", "સોલંકી", "જેતપુર")),
    Prompt("n03", "આ ફોન મનીષભાઈનો છે, હું એમનો દીકરો બોલું છું.", "name", names=("મનીષભાઈ",)),
    Prompt("n04", "હિતેશભાઈ બહાર ગયા છે, સાંજે આવશે.", "name", names=("હિતેશભાઈ",)),
    Prompt("n05", "જીનિયસ પોલીપ્લાસ્ટમાંથી ફોન છે ને?", "name", names=("જીનિયસ", "પોલીપ્લાસ્ટ")),
    Prompt("n06", "રાજકોટની દુકાનમાં માલ પહોંચ્યો નથી.", "name", names=("રાજકોટ",)),
    Prompt("n07", "કિશોરભાઈ ઠક્કર સાથે વાત કરાવો.", "name", names=("કિશોરભાઈ", "ઠક્કર")),
    # ---- payment modes ----
    Prompt("m01", "NEFT કરી દીધું છે, ચેક કરી લેજો.", "mode", names=("NEFT",)),
    Prompt("m02", "Google Pay થી મોકલું કે બેંકમાં?", "mode", names=("Google",)),
    Prompt("m03", "UPI થી પચીસ હજાર મોકલ્યા છે.", "mode", amounts=(25000,), names=("UPI",)),
    Prompt("m04", "ચેક બાઉન્સ થયો હતો, નવો ચેક આપીશ.", "mode", names=("ચેક", "બાઉન્સ")),
    Prompt("m05", "રોકડા આપી દઈશ, માણસ મોકલજો.", "mode", names=("રોકડા",)),
    Prompt("m06", "સ્ટેટમેન્ટ WhatsApp પર મોકલી આપો.", "mode", names=("સ્ટેટમેન્ટ", "WhatsApp")),
    # ---- digits: UTR and cheque numbers, said digit by digit ----
    Prompt("u01", "UTR નંબર છે ચાર પાંચ બે આઠ સાત એક.", "digits", digits="452871", names=("UTR",)),
    Prompt("u02", "ચેક નંબર શૂન્ય શૂન્ય ત્રણ નવ છ બે.", "digits", digits="003962"),
    Prompt("u03", "છેલ્લા ચાર આંકડા છે એક નવ નવ શૂન્ય.", "digits", digits="1990"),
    # ---- Hindi, as dealers switch to it ----
    Prompt("h01", "અગલે સોમવાર કો પચાસ હજાર ભેજ દૂંગા.", "hindi", amounts=(50000,), dated=True, lang="hi"),
    Prompt("h02", "અભી થોડા ટાઈટ ચલ રહા હૈ, મહીને કે આખિર તક કર દૂંગા.", "hindi", dated=True, lang="hi"),
    Prompt("h03", "દો લાખ કા ચેક કલ જમા હો જાએગા.", "hindi", amounts=(200000,), dated=True, lang="hi"),
    Prompt("h04", "હાં બોલિએ, કૌન બોલ રહા હૈ?", "hindi", lang="hi"),
    Prompt("h05", "પેમેન્ટ તો પરસોં હી કર દિયા થા.", "hindi", dated=True, lang="hi"),
    # ---- mixed: everything at once, as it comes on a call ----
    Prompt("x01", "હા બોલો, અત્યારે ડ્રાઈવ કરું છું, પછી ફોન કરજો.", "mixed"),
    Prompt("x02", "એક મિનિટ, બિલ જોઈ લઉં.", "mixed"),
    Prompt("x03", "ઓક્ટોબરનું બિલ સાઠ હજારનું હતું, એ તો ભરી દીધું.", "mixed", amounts=(60000,),
           dated=True),
    Prompt("x04", "તમારા શેઠને કહો કે બે ટકા ડિસ્કાઉન્ટ આપે તો આજે જ RTGS કરું.", "mixed",
           dated=True, names=("ડિસ્કાઉન્ટ", "RTGS")),
]

BY_ID = {p.id: p for p in PROMPTS}
