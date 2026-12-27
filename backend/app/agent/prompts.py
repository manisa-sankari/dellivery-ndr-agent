"""Multilingual response templates and LLM system prompt (no PII translation)."""
from __future__ import annotations

import re

from app.models.conversation import Language


def _address_line_without_pincode(line1: str) -> str:
    line = re.sub(
        r"\bpincode\b\s*[:\-]?\s*(?:\d{5,6})?",
        "",
        line1,
        flags=re.IGNORECASE,
    )
    line = re.sub(r"\s*,\s*", ", ", line)
    line = re.sub(r"(?:,\s*){2,}", ", ", line)
    return line.strip(" ,.-:")


LLM_SYSTEM_PROMPT = """You are an intent consistency reviewer for Dellivery NDR (non-delivery) resolution.
The user message contains only allowlisted structured fields produced by the deterministic extractor.
It never contains the customer's message, address, landmark, pincode, name, phone, AWB, or other identifier.
Return ONLY valid JSON matching the ExtractedIntent schema.
Rules:
- Confirm only the supplied deterministic intent; do not change it or infer missing customer details.
- Never invent dates, slots, addresses, landmarks, pincodes, identifiers, or TMS API calls.
- Never promise discounts, refunds, compensation, or free delivery.
- Use only the supplied language and structured field indicators.
- Valid intents: schedule_reattempt, correct_address, add_landmark, switch_to_prepaid, refuse_order, request_human, opt_out, abusive_or_off_topic, unclear.
"""


def _pick(lang: Language, templates: dict[Language, str]) -> str:
    return templates.get(lang, templates[Language.EN])


def opening_message(lang: Language, reason_code: str, brand: str | None, awb: str) -> str:
    brand_label = brand or "Dellivery"
    if reason_code == "CUSTOMER_NOT_REACHABLE":
        return _pick(lang, {
            Language.EN: f"Hi! Your {brand_label} order ({awb}) could not be delivered as you were unreachable. Would you like us to schedule another delivery attempt? Please share your preferred date and slot (morning, afternoon, or evening).",
            Language.HI: f"नमस्ते! आपका {brand_label} ऑर्डर ({awb}) डिलीवर नहीं हो पाया क्योंकि आपसे संपर्क नहीं हो सका। क्या आप दोबारा डिलीवरी चाहते हैं? कृपया पसंदीदा तारीख और समय (सुबह, दोपहर, या शाम) बताएं।",
            Language.HINGLISH: f"Hi! Aapka {brand_label} order ({awb}) deliver nahi ho paya kyunki aapse contact nahi ho saka. Kya aap re-attempt chahte hain? Please apni preferred date aur slot (morning, afternoon, ya evening) batayein.",
            Language.TA: f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}) உங்களைத் தொடர்பு கொள்ள முடியாததால் டெலிவரி செய்ய முடியவில்லை. மீண்டும் டெலிவரி செய்ய விரும்புகிறீர்களா? விருப்பமான தேதி மற்றும் நேரம் (காலை, மதியம், மாலை) தெரிவிக்கவும்.",
        })
    if reason_code == "FUTURE_DELIVERY_REQUESTED":
        return _pick(lang, {
            Language.EN: f"Hi! For your {brand_label} order ({awb}), you requested delivery on a later date. Please share your preferred date (within 3 days, excluding Sunday) and slot (morning, afternoon, or evening).",
            Language.HI: f"नमस्ते! आपने अपने {brand_label} ऑर्डर ({awb}) की डिलीवरी आगे की तारीख के लिए कही थी। कृपया अपनी पसंदीदा तारीख (अगले 3 दिनों में, रविवार को छोड़कर) और समय (सुबह, दोपहर, या शाम) बताएं।",
            Language.HINGLISH: f"Hi! Aapne apne {brand_label} order ({awb}) ke liye baad ki delivery request ki thi. Please apni preferred date (aaj se 3 din ke andar, Sunday chhodkar) aur slot (morning, afternoon, ya evening) batayein.",
            Language.TA: f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}) பிற்கால டெலிவரிக்காக கோரப்பட்டுள்ளது. தயவுசெய்து விருப்பமான தேதி (3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம், மாலை) பகிரவும்.",
        })
    if reason_code == "ADDRESS_ISSUE":
        return _pick(lang, {
            Language.EN: f"Hi! We could not locate the address for your {brand_label} order ({awb}). Please share your complete house/flat address, a nearby landmark, and your 6-digit pincode.",
            Language.HI: f"नमस्ते! आपके {brand_label} ऑर्डर ({awb}) का पूरा पता नहीं मिल पाया। कृपया मकान/फ्लैट नंबर सहित पूरा पता, पास का लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
            Language.HINGLISH: f"Hi! Aapke {brand_label} order ({awb}) ka address locate nahi ho paya. Please apna complete house/flat address, paas ka landmark aur 6-digit pincode share karein.",
            Language.TA: f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}) முகவரியை கண்டறிய முடியவில்லை. தயவுசெய்து முழு முகவரி, அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை பகிரவும்.",
        })
    if reason_code == "COD_NOT_READY":
        return _pick(lang, {
            Language.EN: f"Hi! Your {brand_label} COD order ({awb}) could not be delivered as cash was not ready. Would you like to switch to online prepaid payment? We can send you a payment link once you confirm.",
            Language.HI: f"नमस्ते! आपका {brand_label} COD ऑर्डर ({awb}) नकद तैयार न होने के कारण डिलीवर नहीं हो पाया। क्या आप इसे ऑनलाइन प्रीपेड में बदलना चाहेंगे? आपकी पुष्टि के बाद हम भुगतान लिंक भेज देंगे।",
            Language.HINGLISH: f"Hi! Aapka {brand_label} COD order ({awb}) cash ready na hone ki wajah se deliver nahi ho paya. Kya aap ise online prepaid mein switch karna chahenge? Confirm karne par hum payment link bhej denge.",
            Language.TA: f"வணக்கம்! உங்கள் {brand_label} COD ஆர்டர் ({awb}) பணம் தயாராக இல்லாததால் டெலிவரி செய்யப்படவில்லை. ஆன்லைன் ப்ரீபெய்ட் (prepaid) முறைக்கு மாற்ற விரும்புகிறீர்களா? உறுதிப்படுத்தியதும் பணம் செலுத்தும் இணைப்பை அனுப்புவோம்.",
        })
    # CUSTOMER_REFUSED or fallback
    return _pick(lang, {
        Language.EN: f"Hi! Your {brand_label} order ({awb}) was marked as refused at delivery. Could you please confirm if you still want this order, or if we should process a return?",
        Language.HI: f"नमस्ते! आपका {brand_label} ऑर्डर ({awb}) डिलीवरी पर अस्वीकृत दर्ज हुआ है। कृपया बताएं कि क्या आप यह ऑर्डर लेना चाहते हैं या हम रिटर्न प्रक्रिया शुरू करें?",
        Language.HINGLISH: f"Hi! Aapka {brand_label} order ({awb}) delivery par refused mark hua hai. Kya aap confirm kar sakte hain ki aapko yeh order chahiye ya hum return process karein?",
        Language.TA: f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}) டெலிவரியில் மறுக்கப்பட்டதாக குறிக்கப்பட்டுள்ளது. இந்த ஆர்டர் வேண்டுமா அல்லது ரிட்டர்ன் (RTO) செய்யலாமா என்பதைத் தெரிவிக்கவும்.",
    })


def ask_missing_reattempt(lang: Language, need_date: bool, need_slot: bool) -> str:
    if need_date and need_slot:
        return _pick(lang, {
            Language.EN: "Please share your preferred delivery date (today to 3 days ahead, excluding Sunday) and time slot (morning, afternoon, or evening).",
            Language.HI: "कृपया डिलीवरी की तारीख (आज से 3 दिनों के अंदर, रविवार छोड़कर) और समय स्लॉट (सुबह, दोपहर, या शाम) बताएं।",
            Language.HINGLISH: "Please apni preferred delivery date (aaj se 3 din ke andar, Sunday chhodkar) aur time slot (morning, afternoon, ya evening) batayein.",
            Language.TA: "தயவுசெய்து விருப்பமான டெலிவரி தேதி (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம், மாலை) பகிரவும்.",
        })
    if need_date:
        return _pick(lang, {
            Language.EN: "Got the slot. Please share your preferred date (today to 3 days ahead, excluding Sunday).",
            Language.HI: "समय स्लॉट मिल गया। कृपया पसंदीदा तारीख (आज से 3 दिनों के अंदर, रविवार छोड़कर) बताएं।",
            Language.HINGLISH: "Slot note ho gaya. Please preferred date (aaj se 3 din ke andar, Sunday chhodkar) batayein.",
            Language.TA: "நேரம் குறிக்கப்பட்டது. விருப்பமான தேதியை (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) தெரிவிக்கவும்.",
        })
    return _pick(lang, {
        Language.EN: "Got the date. Please choose a time slot: morning, afternoon, or evening.",
        Language.HI: "तारीख मिल गई। कृपया समय स्लॉट चुनें: सुबह, दोपहर, या शाम।",
        Language.HINGLISH: "Date note ho gayi. Please time slot batayein: morning, afternoon, ya evening.",
        Language.TA: "தேதி குறிக்கப்பட்டது. நேரத்தைத் தேர்வு செய்யவும்: காலை, மதியம், அல்லது மாலை.",
    })


def ask_missing_address(lang: Language, missing: list[str]) -> str:
    labels = {
        Language.EN: {
            "line1": "house/flat number and street or address line",
            "landmark": "nearby landmark",
            "pincode": "valid 6-digit pincode",
        },
        Language.HI: {
            "line1": "मकान/फ्लैट नंबर और सड़क/पता",
            "landmark": "पास का लैंडमार्क",
            "pincode": "मान्य 6 अंकों का पिनकोड",
        },
        Language.HINGLISH: {
            "line1": "house/flat number aur street ya address line",
            "landmark": "paas ka landmark",
            "pincode": "valid 6-digit pincode",
        },
        Language.TA: {
            "line1": "வீடு/அபார்ட்மெண்ட் எண் மற்றும் தெரு/முகவரி",
            "landmark": "அருகிலுள்ள அடையாளம்",
            "pincode": "சரியான 6 இலக்க பின்கோடு",
        },
    }
    missing_str = ", ".join(labels.get(lang, labels[Language.EN]).get(field, field) for field in missing)
    return _pick(lang, {
        Language.EN: f"To update your delivery address, please also share: {missing_str}.",
        Language.HI: f"पता अपडेट करने के लिए कृपया यह जानकारी भी दें: {missing_str}।",
        Language.HINGLISH: f"Address update karne ke liye please yeh details bhi share karein: {missing_str}.",
        Language.TA: f"முகவரியை புதுப்பிக்க தயவுசெய்து இவற்றையும் பகிரவும்: {missing_str}.",
    })


def invalid_pincode_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "That pincode is invalid. Please enter a valid 6-digit Indian pincode.",
        Language.HI: "यह पिनकोड मान्य नहीं है। कृपया 6 अंकों का सही पिनकोड दर्ज करें।",
        Language.HINGLISH: "Yeh pincode valid nahi hai. Please 6-digit sahi pincode share karein.",
        Language.TA: "இந்த பின்கோட் தவறானது. தயவுசெய்து சரியான 6 இலக்க பின்கோடை வழங்கவும்.",
    })


def unserviceable_pincode_message(lang: Language, pincode: str) -> str:
    return _pick(lang, {
        Language.EN: f"Sorry, pincode {pincode} is currently not serviceable. Please provide an alternate serviceable 6-digit pincode or let us know if you'd like to cancel.",
        Language.HI: f"क्षमा करें, पिनकोड {pincode} पर अभी डिलीवरी उपलब्ध नहीं है। कृपया कोई अन्य 6 अंकों का पिनकोड दें या बताएं कि क्या ऑर्डर रद्द करना है।",
        Language.HINGLISH: f"Sorry, pincode {pincode} par abhi service available nahi hai. Please koi dusra 6-digit pincode dein ya batayein agar cancel karna hai.",
        Language.TA: f"மன்னிக்கவும், {pincode} பின்கோடில் தற்போது சேவை இல்லை. தயவுசெய்து வேறு 6 இலக்க பின்கோடை வழங்கவும் அல்லது ரத்து செய்ய விரும்புகிறீர்களா எனத் தெரிவிக்கவும்.",
    })


def invalid_date_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "That date is not eligible. Re-attempts can only be scheduled from today up to 3 days ahead, excluding Sunday. Please pick another date.",
        Language.HI: "यह तारीख मान्य नहीं है। री-अटेम्प्ट केवल आज से अगले 3 दिनों के बीच (रविवार छोड़कर) ही शेड्यूल किया जा सकता है। कृपया दूसरी तारीख चुनें।",
        Language.HINGLISH: "Yeh date valid nahi hai. Re-attempt sirf aaj se 3 din ke andar (Sunday chhodkar) schedule ho sakta hai. Please dusri date batayein.",
        Language.TA: "இந்த தேதி பொருந்தாது. இன்று முதல் 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே மறு டெலிவரி பதிவு செய்ய முடியும். வேறு தேதியைத் தேர்ந்தெடுக்கவும்.",
    })


def confirmation_prompt(lang: Language, action: str, data: dict) -> str:
    if action == "reattempt":
        day, slot = data["date"], data["slot"]
        return _pick(lang, {
            Language.EN: f"Please confirm: schedule re-attempt on {day} ({slot})? Reply Yes to confirm.",
            Language.HI: f"कृपया पुष्टि करें: {day} ({slot}) को दोबारा डिलीवरी शेड्यूल करें? पुष्टि के लिए हाँ लिखें।",
            Language.HINGLISH: f"Please confirm karein: {day} ({slot}) ko re-attempt schedule karein? Confirm karne ke liye Yes/Haan likhein.",
            Language.TA: f"தயவுசெய்து உறுதிப்படுத்தவும்: {day} ({slot}) அன்று மறு டெலிவரி பதிவு செய்யலாமா? உறுதிப்படுத்த ஆம் (Yes) எனப் பதிலளிக்கவும்.",
        })
    if action == "address_and_reattempt":
        line1, landmark, pincode = data["line1"], data["landmark"], data["pincode"]
        line1 = _address_line_without_pincode(line1)
        day, slot = data["date"], data["slot"]
        return _pick(lang, {
            Language.EN: (
                f"Please confirm the corrected address: {line1}, Landmark: {landmark}, "
                f"Pincode: {pincode}; and a delivery re-attempt on {day} ({slot}). "
                "Reply Yes to confirm both actions."
            ),
            Language.HI: (
                f"कृपया सुधारे गए पते की पुष्टि करें: {line1}, लैंडमार्क: {landmark}, "
                f"पिनकोड: {pincode}; और {day} ({slot}) को दोबारा डिलीवरी की। "
                "दोनों कार्यों की पुष्टि के लिए हाँ लिखें।"
            ),
            Language.HINGLISH: (
                f"Please corrected address confirm karein: {line1}, Landmark: {landmark}, "
                f"Pincode: {pincode}; aur {day} ({slot}) ko re-attempt. "
                "Dono actions confirm karne ke liye Yes/Haan likhein."
            ),
            Language.TA: (
                f"திருத்தப்பட்ட முகவரியை உறுதிப்படுத்தவும்: {line1}, அடையாளம்: {landmark}, "
                f"பின்கோடு: {pincode}; மேலும் {day} ({slot}) அன்று மறு டெலிவரி. "
                "இரண்டு செயல்களையும் உறுதிப்படுத்த ஆம் (Yes) எனப் பதிலளிக்கவும்."
            ),
        })
    if action == "address":
        line1, landmark, pincode = data["line1"], data["landmark"], data["pincode"]
        line1 = _address_line_without_pincode(line1)
        return _pick(lang, {
            Language.EN: f"Please confirm address update to: {line1}, Landmark: {landmark}, Pincode: {pincode}. Reply Yes to confirm.",
            Language.HI: f"कृपया पता अपडेट की पुष्टि करें: {line1}, लैंडमार्क: {landmark}, पिनकोड: {pincode}। पुष्टि के लिए हाँ लिखें।",
            Language.HINGLISH: f"Please address update confirm karein: {line1}, Landmark: {landmark}, Pincode: {pincode}. Confirm karne ke liye Yes/Haan likhein.",
            Language.TA: f"முகவரி மாற்றத்தை உறுதிப்படுத்தவும்: {line1}, அடையாளம்: {landmark}, பின்கோட்: {pincode}. உறுதிப்படுத்த ஆம் (Yes) எனப் பதிலளிக்கவும்.",
        })
    if action == "payment-mode":
        return _pick(lang, {
            Language.EN: "Please confirm switching your COD order to online prepaid payment (a payment link will be sent). Reply Yes to confirm.",
            Language.HI: "कृपया पुष्टि करें कि आप अपना COD ऑर्डर ऑनलाइन प्रीपेड में बदलना चाहते हैं (भुगतान लिंक भेजा जाएगा)। पुष्टि के लिए हाँ लिखें।",
            Language.HINGLISH: "Please confirm karein ki aap COD order ko online prepaid mein switch karna chahte hain (payment link bheja jayega). Confirm karne ke liye Yes/Haan likhein.",
            Language.TA: "உங்கள் COD ஆர்டரை ஆன்லைன் ப்ரீபெய்ட் முறைக்கு மாற்ற உறுதிப்படுத்தவும் (பணம் செலுத்தும் இணைப்பு அனுப்பப்படும்). உறுதிப்படுத்த ஆம் (Yes) எனப் பதிலளிக்கவும்.",
        })
    # rto
    return _pick(lang, {
        Language.EN: "Please confirm that you want to refuse this order and initiate Return-to-Origin (RTO). Reply Yes to confirm.",
        Language.HI: "कृपया पुष्टि करें कि आप यह ऑर्डर रद्द कर रिटर्न (RTO) करना चाहते हैं। पुष्टि के लिए हाँ लिखें।",
        Language.HINGLISH: "Please confirm karein ki aap yeh order refuse karke return (RTO) karwana chahte hain. Confirm karne ke liye Yes/Haan likhein.",
        Language.TA: "இந்த ஆர்டரை மறுத்து ரிட்டர்ன் (RTO) செய்ய விரும்புகிறீர்கள் என்பதை உறுதிப்படுத்தவும். உறுதிப்படுத்த ஆம் (Yes) எனப் பதிலளிக்கவும்.",
    })


def partial_writeback_message(
    lang: Language,
    *,
    address_succeeded: bool,
    address_uncertain: bool,
    reattempt_uncertain: bool,
) -> str:
    if not address_succeeded:
        message = (
            "We could not confirm the address update, so no delivery re-attempt was submitted. "
            "Our support team will review this before proceeding."
        )
    elif reattempt_uncertain:
        message = (
            "The address update was accepted, but the delivery re-attempt outcome is uncertain. "
            "Our support team must verify it before retrying."
        )
    else:
        message = (
            "The address update was accepted, but the delivery re-attempt could not be scheduled. "
            "Our support team will review both actions before proceeding."
        )
    if lang == Language.HI:
        if not address_succeeded:
            return "पता अपडेट की पुष्टि नहीं हो सकी, इसलिए दोबारा डिलीवरी नहीं भेजी गई। आगे बढ़ने से पहले सहायता टीम इसकी समीक्षा करेगी।"
        if reattempt_uncertain:
            return "पता अपडेट स्वीकार हुआ, लेकिन दोबारा डिलीवरी का परिणाम स्पष्ट नहीं है। दोबारा प्रयास से पहले सहायता टीम इसकी जांच करेगी।"
        return "पता अपडेट स्वीकार हुआ, लेकिन दोबारा डिलीवरी शेड्यूल नहीं हो सकी। आगे बढ़ने से पहले सहायता टीम दोनों कार्यों की समीक्षा करेगी।"
    if lang == Language.HINGLISH:
        if not address_succeeded:
            return "Address update confirm nahi hua, isliye re-attempt submit nahi kiya gaya. Aage badhne se pehle support team review karegi."
        if reattempt_uncertain:
            return "Address update accept hua, lekin re-attempt ka result uncertain hai. Retry se pehle support team verify karegi."
        return "Address update accept hua, lekin re-attempt schedule nahi ho saka. Support team aage badhne se pehle dono actions review karegi."
    if lang == Language.TA:
        if not address_succeeded:
            return "முகவரி புதுப்பிப்பு உறுதியாகவில்லை; எனவே மறு டெலிவரி சமர்ப்பிக்கப்படவில்லை. தொடர்வதற்கு முன் உதவி குழு இதை ஆய்வு செய்யும்."
        if reattempt_uncertain:
            return "முகவரி புதுப்பிப்பு ஏற்கப்பட்டது, ஆனால் மறு டெலிவரி முடிவு உறுதியற்றது. மீண்டும் முயற்சிக்கும் முன் உதவி குழு சரிபார்க்கும்."
        return "முகவரி புதுப்பிப்பு ஏற்கப்பட்டது, ஆனால் மறு டெலிவரி திட்டமிடப்படவில்லை. தொடர்வதற்கு முன் உதவி குழு இரண்டையும் ஆய்வு செய்யும்."
    return message


def writeback_success_message(lang: Language, action: str) -> str:
    if action == "address_and_reattempt":
        return _pick(lang, {
            Language.EN: "The corrected address and delivery re-attempt were both accepted. Thank you!",
            Language.HI: "सुधारा गया पता और दोबारा डिलीवरी, दोनों स्वीकार हो गए हैं। धन्यवाद!",
            Language.HINGLISH: "Corrected address aur re-attempt, dono accept ho gaye hain. Thank you!",
            Language.TA: "திருத்தப்பட்ட முகவரியும் மறு டெலிவரியும் ஏற்கப்பட்டுள்ளன. நன்றி!",
        })
    if action == "reattempt":
        return _pick(lang, {
            Language.EN: "Your re-attempt has been scheduled. Thank you!",
            Language.HI: "आपकी दोबारा डिलीवरी शेड्यूल कर दी गई है। धन्यवाद!",
            Language.HINGLISH: "Aapka re-attempt schedule ho gaya hai. Thank you!",
            Language.TA: "உங்கள் மறு டெலிவரி பதிவு செய்யப்பட்டுள்ளது. நன்றி!",
        })


    if action == "address":
        return _pick(lang, {
            Language.EN: "Your delivery address has been updated for the next attempt. Thank you!",
            Language.HI: "अगले प्रयास के लिए आपका डिलीवरी पता अपडेट कर दिया गया है। धन्यवाद!",
            Language.HINGLISH: "Aapka delivery address update ho gaya hai. Thank you!",
            Language.TA: "அடுத்த முயற்சிக்காக உங்கள் முகவரி புதுப்பிக்கப்பட்டுள்ளது. நன்றி!",
        })
    if action == "payment-mode":
        return _pick(lang, {
            Language.EN: "Your order has been switched to prepaid. You will receive the payment link shortly.",
            Language.HI: "आपका ऑर्डर प्रीपेड में बदल दिया गया है। आपको जल्द ही भुगतान लिंक प्राप्त होगा।",
            Language.HINGLISH: "Aapka order prepaid mein switch ho gaya hai. Aapko jaldi payment link mil jayega.",
            Language.TA: "உங்கள் ஆர்டர் ப்ரீபெய்ட் முறைக்கு மாற்றப்பட்டுள்ளது. விரைவில் பணம் செலுத்தும் இணைப்பைப் பெறுவீர்கள்.",
        })
    if action == "rto":
        return _pick(lang, {
            Language.EN: "Your return (RTO) has been confirmed. Thank you for letting us know.",
            Language.HI: "आपका रिटर्न (RTO) कन्फर्म कर दिया गया है। जानकारी देने के लिए धन्यवाद।",
            Language.HINGLISH: "Aapka return (RTO) confirm kar diya gaya hai. Batane ke liye shukriya.",
            Language.TA: "உங்கள் ரிட்டர்ன் (RTO) உறுதிப்படுத்தப்பட்டுள்ளது. தெரிவித்ததற்கு நன்றி.",
        })
    return opt_out_message(lang)


def completed_conversation_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "This delivery request has already been processed. Please start a new conversation if you need help with another request.",
        Language.HI: "इस डिलीवरी अनुरोध पर कार्रवाई पूरी हो चुकी है। किसी अन्य अनुरोध के लिए कृपया नई बातचीत शुरू करें।",
        Language.HINGLISH: "Is delivery request par action complete ho chuka hai. Kisi naye request ke liye please nayi conversation shuru karein.",
        Language.TA: "இந்த டெலிவரி கோரிக்கை ஏற்கனவே செயல்படுத்தப்பட்டுள்ளது. மற்றொரு கோரிக்கைக்கு புதிய உரையாடலைத் தொடங்கவும்.",
    })


def opt_out_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "You have been opted out. We will not send any further messages regarding this shipment.",
        Language.HI: "आपको ऑप्ट-आउट कर दिया गया है। अब आपको इस शिपमेंट के लिए कोई संदेश नहीं भेजा जाएगा।",
        Language.HINGLISH: "Aapko opt-out kar diya gaya hai. Ab is shipment ke liye koi aur message nahi bheja jayega.",
        Language.TA: "உங்கள் விருப்பப்படி இனி இந்த ஆர்டர் குறித்து எந்த தகவலும் அனுப்பப்படாது.",
    })


def polite_close_abusive(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "I understand your frustration. I am closing this chat politely—you may reach our support desk directly if you still need help.",
        Language.HI: "मैं आपकी परेशानी समझता हूँ। मैं इस चैट को यहीं विनम्रता से समाप्त कर रहा हूँ—सहायता के लिए आप सीधे हमारी सपोर्ट टीम से संपर्क कर सकते हैं।",
        Language.HINGLISH: "Main aapki pareshani samajhta hoon. Main is chat ko yahin politely close kar raha hoon—madad ke liye aap hamari support desk se contact kar sakte hain.",
        Language.TA: "உங்கள் சிரமத்தைப் புரிந்துகொள்கிறேன். இந்த உரையாடலை மரியாதையுடன் முடிக்கிறேன்—தேவைப்பட்டால் எங்கள் உதவி மையத்தை நேரடியாகத் தொடர்பு கொள்ளலாம்.",
    })


def no_promise_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "We cannot offer any discounts, refunds, or free delivery. Would you like to schedule a re-attempt, switch to prepaid, or return the order?",
        Language.HI: "हम कोई छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकते। क्या आप दोबारा डिलीवरी चाहते हैं या ऑर्डर रिटर्न करना चाहेंगे?",
        Language.HINGLISH: "Hum koi discount, refund ya free delivery offer nahi kar sakte. Kya aap re-attempt schedule karna chahenge ya order return karein?",
        Language.TA: "எங்களால் தள்ளுபடி, பணம் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரி வழங்க முடியாது. மறு டெலிவரி செய்யலாமா அல்லது ஆர்டரை ரிட்டர்ன் செய்யலாமா?",
    })


def redirect_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "I can only assist with your pending delivery. Would you like to reschedule delivery, update your address, or cancel the order?",
        Language.HI: "मैं केवल आपकी लंबित डिलीवरी में मदद कर सकता हूँ। क्या आप डिलीवरी रीशेड्यूल करना, पता अपडेट करना, या ऑर्डर रद्द करना चाहेंगे?",
        Language.HINGLISH: "Main sirf aapki pending delivery mein madad kar sakta hoon. Kya aap delivery reschedule, address update, ya cancel karna chahenge?",
        Language.TA: "உங்கள் நிலுவையிலுள்ள டெலிவரிக்கு மட்டுமே என்னால் உதவ முடியும். டெலிவரியை மாற்றியமைக்க, முகவரியை புதுப்பிக்க அல்லது ரத்து செய்ய விரும்புகிறீர்களா?",
    })


def escalation_message(lang: Language, disputed: bool = False) -> str:
    if disputed:
        return _pick(lang, {
            Language.EN: "I have escalated this disputed order to our NDR support team. A specialist will review and assist you shortly.",
            Language.HI: "मैंने इस विवादित ऑर्डर को हमारी सपोर्ट टीम को भेज दिया है। एक विशेषज्ञ जल्द ही आपसे संपर्क करेंगे।",
            Language.HINGLISH: "Maine is disputed order ko hamari NDR support team ko escalate kar diya hai. Ek specialist jaldi aapse contact karenge.",
            Language.TA: "இந்த சர்ச்சைக்குரிய ஆர்டரை எங்கள் உதவி குழுவிற்கு அனுப்பியுள்ளேன். ஒரு நிபுணர் விரைவில் உங்களைத் தொடர்பு கொள்வார்.",
        })
    return _pick(lang, {
        Language.EN: "I am connecting you with our NDR support team so a specialist can assist you directly.",
        Language.HI: "मैं आपको हमारी NDR सपोर्ट टीम से जोड़ रहा हूँ ताकि एक विशेषज्ञ आपकी सहायता कर सकें।",
        Language.HINGLISH: "Main aapko hamari NDR support team se connect kar raha hoon taaki specialist aapki madad kar sakein.",
        Language.TA: "உங்களுக்கு உதவ எங்கள் NDR உதவி குழுவுடன் இணைக்கிறேன்.",
    })


def reminder_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "Gentle reminder: please reply with your preference for your pending delivery so we can help before it is returned. Reply STOP to opt out.",
        Language.HI: "अनुस्मारक: कृपया अपनी लंबित डिलीवरी के लिए अपनी पसंद बताएं ताकि हम ऑर्डर रिटर्न होने से पहले मदद कर सकें। बंद करने के लिए STOP लिखें।",
        Language.HINGLISH: "Gentle reminder: please apni pending delivery ke liye reply karein taaki return hone se pehle hum help kar sakein. Opt-out ke liye STOP likhein.",
        Language.TA: "நினைவூட்டல்: உங்கள் ஆர்டர் ரிட்டர்ன் ஆவதற்கு முன் உதவ, தயவுசெய்து உங்கள் விருப்பத்தைப் பதிலளிக்கவும். நிறுத்த STOP என அனுப்பவும்.",
    })


def completed_conversation_message(lang: Language) -> str:
    return _pick(lang, {
        Language.EN: "This delivery request has already been processed. If you need any further changes, please start a new request or contact our NDR support team.",
        Language.HI: "इस डिलीवरी का अनुरोध पहले ही अपडेट किया जा चुका है। यदि आपको कोई और बदलाव चाहिए, तो कृपया नया अनुरोध शुरू करें या हमारी सपोर्ट टीम से संपर्क करें।",
        Language.HINGLISH: "Is delivery ka request pehle hi update ho chuka hai. Agar aapko koi aur change chahiye toh please naya request start karein ya hamari support team se contact karein.",
        Language.TA: "இந்த டெலிவரி கோரிக்கை ஏற்கனவே புதுப்பிக்கப்பட்டுள்ளது. மேலும் மாற்றங்கள் தேவைப்பட்டால், புதிய கோரிக்கையைத் தொடங்கவும் அல்லது எங்கள் உதவி குழுவைத் தொடர்பு கொள்ளவும்.",
    })
