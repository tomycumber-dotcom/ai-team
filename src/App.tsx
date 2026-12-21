const languages = [
  { code: "FR", name: "الفرنسية", detail: "قواعد، مفردات ومحادثة", color: "lavender", mark: "Fr" },
  { code: "EN", name: "الإنجليزية", detail: "تطوير الطلاقة والدقة", color: "mint", mark: "En" },
  { code: "AR", name: "العربية", detail: "نحو وبلاغة وتعبير", color: "sand", mark: "ض" }
];

function App() {
  return (
    <main className="page-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="LINGUA الصفحة الرئيسية">
          <span className="brand-mark">L</span>
          <span>LINGUA</span>
        </a>
        <div className="topbar-note"><span className="status-dot" /> مساحة تعلمك الشخصية</div>
        <button className="profile-button" type="button" aria-label="الملف الشخصي">م</button>
      </header>

      <section className="welcome">
        <div className="welcome-copy">
          <p className="eyebrow">تعلّم بفهم، وتقدّم بثبات</p>
          <h1>كل لغة لها<br /><span>رحلتها الخاصة.</span></h1>
          <p className="welcome-description">
            مسارات تتطور معك، ومعلم يلاحظ ما تتقنه وما يحتاج إلى تدريب إضافي.
          </p>
          <a className="primary-link" href="#languages">اكتشف مساراتك <span aria-hidden="true">←</span></a>
        </div>
        <div className="welcome-art" aria-hidden="true">
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
          <div className="orbit-core"><span>أ</span><i>·</i><span>A</span></div>
          <span className="float-note note-one">Bonjour</span>
          <span className="float-note note-two">Learn</span>
          <span className="float-note note-three">تعلّم</span>
        </div>
      </section>

      <section className="language-section" id="languages">
        <div className="section-heading">
          <div>
            <p className="eyebrow">ابدأ من حيث أنت</p>
            <h2>مسارات اللغات</h2>
          </div>
          <span className="section-caption">لكل لغة تقدم وذاكرة مستقلان</span>
        </div>
        <div className="language-grid">
          {languages.map((language) => (
            <article className="language-card" key={language.code}>
              <div className={`language-symbol ${language.color}`}>{language.mark}</div>
              <div className="language-content">
                <span className="language-code">{language.code}</span>
                <h3>{language.name}</h3>
                <p>{language.detail}</p>
              </div>
              <button className="arrow-button" type="button" aria-label={`فتح مسار ${language.name}`} disabled>
                <span aria-hidden="true">←</span>
              </button>
            </article>
          ))}
        </div>
      </section>

      <footer className="footer">
        <span>LINGUA LEARNING</span>
        <span>نسخة تأسيسية — ستُفعّل المسارات بعد إعداد الحسابات والبيانات.</span>
      </footer>
    </main>
  );
}

export default App;
