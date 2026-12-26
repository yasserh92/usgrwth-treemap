# USGRWTH Treemap Modern & Auto-Update Engine

برنامج Treemap عصري لصندوق **Lunate S&P US Shariah Growth ETF (USGRWTH)** المدرس في سوق أبوظبي للأوراق المالية (ADX).

## المميزات
- **تحديث تلقائي مجدول:** يتم استخراج الأوزان تلقائياً مرتين يومياً (08:00 صباحاً و 13:00 ظهراً بتوقيت بغداد) من موقع Lunate الرسمي عبر GitHub Actions.
- **تحديث فوري عند الفتح:** يقرأ ملف `data.json` المحدث دائماً بحقن أحدث البيانات والرسوم دون أي أخطاء.
- **روابط مباشرة لكل شركة:** زر **Yahoo Finance** وزر **TradingView** متوفران في النافذة المنبثقة لكل شركة.
- **شعارات متكاملة:** تشمل جميع الشركات الـ 31 المكونة للصندوق (بما فيها Palo Alto Networks - PANW).
- **واجهة عصرية وسريعة:** Glassmorphism + Dark/Light Theme + Animations ناعمة وخفيفة على موارد الجهاز.

## الاستضافة والنشر عبر GitHub Pages
1. ارفع هذا المجلد إلى حسابك في GitHub.
2. انزل إلى **Settings** > **Pages** واختر الفرع `master` أو `main` للـ Source.
3. تفقد تبويب **Actions** لضمان تفعيل الـ Workflow المجدول تلقائياً (`.github/workflows/update.yml`).
