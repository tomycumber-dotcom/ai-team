# مواصفات سجل النماذج والقدرات والحصص (Model & Quota Schema)

## كيف تضيف أي خدمة ذكاء اصطناعي جديدة بدون تعديل الكود؟
الشرط الوحيد: أن توفّر الخدمة واجهة **OpenAI-compatible HTTPS API** (و`tool_calling` للنماذج التي تحتاج أدوات).

### 1. المفاتيح السرية (في GitHub → Settings → Secrets and variables → Actions → **Secrets**)
ضع مفتاح كل خدمة جديدة داخل **Secret واحد** اسمه `MODEL_PROVIDER_KEYS_JSON`:
```json
{
  "GROQ_API_KEY": "gsk_xxxxxxxxxxxx",
  "MISTRAL_API_KEY": "xxxxxxxxxxxx"
}
```
*(أما المزوّدون الأربعة المدمجون — `GEMINI_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`, `XKIRO_API_KEY` — فيمكن إبقاؤهم في أسرارهم الحالية كما هي.)*

### 2. تعريف المسارات (في GitHub → Settings → Secrets and variables → Actions → **Variables**)
ضع تعريف النماذج داخل متغير اسمه `MODEL_ROUTES_JSON`:
```json
{
  "groq-llama-70b": {
    "provider": "Groq",
    "base_url": "https://api.groq.com/openai/v1",
    "model": "MODEL_ID_HERE",
    "secret_name": "GROQ_API_KEY",
    "role": "Fast reasoning & coding",
    "quality_tier": 3,
    "token_budget": 100000,
    "request_budget": 30,
    "capabilities": ["planning", "reasoning", "coding", "code_review", "tool_calling"],
    "task_types": ["planning", "implementation", "review", "testing", "inspection"],
    "context_window": 128000,
    "supports_tools": true
  },
  "mistral-small": {
    "provider": "Mistral",
    "base_url": "https://api.mistral.ai/v1",
    "model": "MODEL_ID_HERE",
    "secret_name": "MISTRAL_API_KEY",
    "role": "Light repo scout & docs",
    "quality_tier": 1,
    "token_budget": 80000,
    "request_budget": 40,
    "capabilities": ["reasoning", "tool_calling", "analysis"],
    "task_types": ["inspection", "documentation", "research"],
    "context_window": 32000,
    "supports_tools": true
  }
}
```

## معنى `quality_tier`
- **`3` (قوي/رئيسي):** مناسب لطبقة **المشرف** ومهام البرمجة/المراجعة الصعبة.
- **`2` (متوازن):** مناسب لطبقة **فريق العمل** لمعظم المهام المتوسطة.
- **`1` (خفيف/سريع):** مثالي لطبقة **فريق المشرف** (قراءة المستودع، التلخيص، التوثيق البسيط) لحماية حصة المشرف!
