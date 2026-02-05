import os
import psycopg2
import anthropic
from flask import Flask, render_template, g, request, jsonify

app = Flask(__name__)

# Load API key from file or environment
def get_api_key():
    key_file = os.path.join(os.path.dirname(__file__), '.anthropic_key')
    if os.path.exists(key_file):
        with open(key_file, 'r') as f:
            return f.read().strip()
    return os.environ.get('ANTHROPIC_API_KEY')

anthropic_client = anthropic.Anthropic(api_key=get_api_key())

DATABASE_CONFIG = {
    'host': 'localhost',
    'port': 5433,
    'dbname': 'gotquestions',
    'user': 'flx',
    'password': 'flx'
}


def get_db():
    if 'db' not in g:
        g.db = psycopg2.connect(**DATABASE_CONFIG)
    return g.db


def init_db():
    """Create necessary tables if they don't exist."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS evaluation_sets (
            id SERIAL PRIMARY KEY,
            pack_id INTEGER UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS evaluation_results (
            id SERIAL PRIMARY KEY,
            prompt_id INTEGER NOT NULL,
            pack_id INTEGER NOT NULL,
            pack_title TEXT NOT NULL,
            difficulty TEXT,
            model TEXT NOT NULL,
            total_correct INTEGER NOT NULL,
            total_questions INTEGER NOT NULL,
            tour_results TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS evaluation_details (
            id SERIAL PRIMARY KEY,
            evaluation_id INTEGER NOT NULL REFERENCES evaluation_results(id) ON DELETE CASCADE,
            question_number INTEGER NOT NULL,
            tour_number INTEGER NOT NULL,
            question_text TEXT NOT NULL,
            correct_answer TEXT NOT NULL,
            llm_answer TEXT NOT NULL,
            is_correct BOOLEAN NOT NULL
        )
    ''')
    db.commit()
    cur.close()


@app.before_request
def ensure_tables():
    """Ensure required tables exist on first request."""
    if not hasattr(app, '_tables_initialized'):
        init_db()
        app._tables_initialized = True


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()


@app.route('/')
def index():
    """List all tournaments (packs)."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        SELECT id, title, "longTitle", "startDate", questions, dls
        FROM qbase_pack
        WHERE published = true
        ORDER BY "startDate" DESC NULLS LAST, id DESC
    ''')
    tournaments = cur.fetchall()
    cur.close()
    return render_template('index.html', tournaments=tournaments, active_tab='tournaments')


@app.route('/tournament/<int:pack_id>')
def tournament(pack_id):
    """Show all questions for a tournament, structured by tours."""
    db = get_db()
    cur = db.cursor()

    # Get tournament info
    cur.execute('''
        SELECT id, title, "longTitle", "startDate", info
        FROM qbase_pack
        WHERE id = %s
    ''', (pack_id,))
    pack = cur.fetchone()

    if not pack:
        return "Tournament not found", 404

    # Check if in evaluation set
    cur.execute('SELECT 1 FROM evaluation_sets WHERE pack_id = %s', (pack_id,))
    is_in_eval_set = cur.fetchone() is not None

    # Get tours for this pack
    cur.execute('''
        SELECT id, number, title, info, ordering
        FROM qbase_tour
        WHERE pack_id = %s
        ORDER BY ordering, number
    ''', (pack_id,))
    tours = cur.fetchall()

    # Get questions for each tour
    tours_with_questions = []
    for tour in tours:
        tour_id = tour[0]
        cur.execute('''
            SELECT number, text, "razdatkaText", answer, zachet, comment, source, ordering
            FROM qbase_question
            WHERE tour_id = %s AND "takenDown" = false
            ORDER BY ordering, number
        ''', (tour_id,))
        questions = cur.fetchall()
        tours_with_questions.append({
            'id': tour[0],
            'number': tour[1],
            'title': tour[2],
            'info': tour[3],
            'questions': questions
        })

    # Get prompts for selector
    cur = db.cursor()
    cur.execute('SELECT id, name FROM prompts ORDER BY id')
    prompts = cur.fetchall()
    cur.close()

    return render_template('tournament.html', pack=pack, tours=tours_with_questions,
                          prompts=prompts, active_tab='tournaments', is_in_eval_set=is_in_eval_set)


@app.route('/evaluation-sets')
def evaluation_sets_page():
    """List tournaments in evaluation sets."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        SELECT p.id, p.title, p."longTitle", p."startDate", p.questions, p.dls
        FROM qbase_pack p
        JOIN evaluation_sets e ON p.id = e.pack_id
        ORDER BY e.created_at DESC
    ''')
    tournaments = cur.fetchall()
    cur.close()
    return render_template('evaluation_sets.html', tournaments=tournaments, active_tab='evaluation_sets')


@app.route('/api/evaluation-sets/<int:pack_id>', methods=['GET'])
def get_evaluation_set(pack_id):
    """Check if a tournament is in evaluation set."""
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT 1 FROM evaluation_sets WHERE pack_id = %s', (pack_id,))
    is_in_set = cur.fetchone() is not None
    cur.close()
    return jsonify({'in_eval_set': is_in_set})


@app.route('/api/evaluation-sets', methods=['POST'])
def add_to_evaluation_set():
    """Add tournament to evaluation set."""
    data = request.get_json()
    pack_id = data.get('pack_id')

    if not pack_id:
        return jsonify({'error': 'pack_id is required'}), 400

    db = get_db()
    cur = db.cursor()
    try:
        cur.execute('INSERT INTO evaluation_sets (pack_id) VALUES (%s) ON CONFLICT (pack_id) DO NOTHING',
                   (pack_id,))
        db.commit()
        cur.close()
        return jsonify({'success': True})
    except Exception as e:
        db.rollback()
        cur.close()
        return jsonify({'error': str(e)}), 400


@app.route('/api/evaluation-sets/<int:pack_id>', methods=['DELETE'])
def remove_from_evaluation_set(pack_id):
    """Remove tournament from evaluation set."""
    db = get_db()
    cur = db.cursor()
    cur.execute('DELETE FROM evaluation_sets WHERE pack_id = %s', (pack_id,))
    db.commit()
    cur.close()
    return jsonify({'success': True})


@app.route('/api/evaluation-sets', methods=['GET'])
def list_evaluation_sets():
    """List all evaluation sets with tournament details."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        SELECT p.id, p.title, p.dls
        FROM qbase_pack p
        JOIN evaluation_sets e ON p.id = e.pack_id
        ORDER BY e.created_at DESC
    ''')
    sets = []
    for row in cur.fetchall():
        difficulty = row[2][0] if row[2] and len(row[2]) > 0 else None
        sets.append({
            'pack_id': row[0],
            'title': row[1],
            'difficulty': difficulty
        })
    cur.close()
    return jsonify(sets)


@app.route('/api/pack-questions/<int:pack_id>', methods=['GET'])
def get_pack_questions(pack_id):
    """Get all questions from a pack for evaluation."""
    db = get_db()
    cur = db.cursor()

    # Get pack info
    cur.execute('SELECT title, dls FROM qbase_pack WHERE id = %s', (pack_id,))
    pack_row = cur.fetchone()
    if not pack_row:
        cur.close()
        return jsonify({'error': 'Pack not found'}), 404

    pack_title = pack_row[0]
    difficulty = pack_row[1][0] if pack_row[1] and len(pack_row[1]) > 0 else None

    # Get all tours and questions
    cur.execute('''
        SELECT t.id, t.number, t.title
        FROM qbase_tour t
        WHERE t.pack_id = %s
        ORDER BY t.ordering, t.number
    ''', (pack_id,))
    tours = cur.fetchall()

    result = {
        'pack_id': pack_id,
        'pack_title': pack_title,
        'difficulty': difficulty,
        'tours': []
    }

    for tour in tours:
        tour_id, tour_number, tour_title = tour
        cur.execute('''
            SELECT number, text, "razdatkaText", answer, zachet, comment, source
            FROM qbase_question
            WHERE tour_id = %s AND "takenDown" = false
            ORDER BY ordering, number
        ''', (tour_id,))
        questions = cur.fetchall()

        tour_data = {
            'tour_number': tour_number,
            'tour_title': tour_title,
            'questions': []
        }

        for q in questions:
            tour_data['questions'].append({
                'number': q[0],
                'text': q[1],
                'razdatka': q[2],
                'answer': q[3],
                'zachet': q[4],
                'comment': q[5],
                'source': q[6]
            })

        result['tours'].append(tour_data)

    cur.close()
    return jsonify(result)


@app.route('/api/evaluate-question', methods=['POST'])
def evaluate_single_question():
    """Evaluate a single question."""
    data = request.get_json()
    question_text = data.get('question', '')
    razdatka = data.get('razdatka', '')
    answer = data.get('answer', '')
    zachet = data.get('zachet', '')
    comment = data.get('comment', '')
    source = data.get('source', '')
    model_key = data.get('model', 'haiku')
    prompt_id = data.get('prompt_id')

    if not question_text or not answer:
        return jsonify({'error': 'question and answer are required'}), 400

    system_prompt = get_prompt_content(prompt_id)
    model_id = MODELS.get(model_key, MODELS['haiku'])

    # Build question for LLM
    prompt_parts = []
    if razdatka:
        prompt_parts.append(f"Раздаточный материал:\n{razdatka}\n")
    prompt_parts.append(f"Вопрос:\n{question_text}")
    full_question = "\n".join(prompt_parts)

    try:
        # Get LLM answer
        llm_answer = ask_model(model_id, full_question, system_prompt)

        # Evaluate the answer
        eval_parts = [
            f"ВОПРОС:\n{question_text}",
            f"\nАВТОРСКИЙ ОТВЕТ:\n{answer}"
        ]
        if zachet:
            eval_parts.append(f"\nЗАЧЁТ (допустимые варианты):\n{zachet}")
        if comment:
            eval_parts.append(f"\nКОММЕНТАРИЙ:\n{comment}")
        if source:
            eval_parts.append(f"\nИСТОЧНИК:\n{source}")
        eval_parts.append(f"\nОТВЕТ КОМАНДЫ (для проверки):\n{llm_answer}")

        eval_request = "\n".join(eval_parts)

        eval_message = anthropic_client.messages.create(
            model="claude-sonnet-4-5-20250929",
            max_tokens=10,
            system=EVALUATION_PROMPT,
            messages=[{"role": "user", "content": eval_request}]
        )
        eval_result = eval_message.content[0].text.strip().upper()
        is_correct = eval_result == "CORRECT"

        return jsonify({'correct': is_correct, 'llm_answer': llm_answer})

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/evaluation-results', methods=['POST'])
def save_evaluation_result():
    """Save evaluation result to database."""
    data = request.get_json()

    db = get_db()
    cur = db.cursor()
    try:
        cur.execute('''
            INSERT INTO evaluation_results
            (prompt_id, pack_id, pack_title, difficulty, model, total_correct, total_questions, tour_results)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, created_at
        ''', (
            data['prompt_id'],
            data['pack_id'],
            data['pack_title'],
            data.get('difficulty'),
            data['model'],
            data['total_correct'],
            data['total_questions'],
            data['tour_results']
        ))
        row = cur.fetchone()
        evaluation_id = row[0]
        created_at = row[1]

        # Save details if provided
        details = data.get('details', [])
        for detail in details:
            cur.execute('''
                INSERT INTO evaluation_details
                (evaluation_id, question_number, tour_number, question_text, correct_answer, llm_answer, is_correct)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            ''', (
                evaluation_id,
                detail['question_number'],
                detail['tour_number'],
                detail['question_text'],
                detail['correct_answer'],
                detail['llm_answer'],
                detail['is_correct']
            ))

        db.commit()
        cur.close()
        return jsonify({
            'id': evaluation_id,
            'created_at': created_at.strftime('%d.%m.%Y %H:%M')
        })
    except Exception as e:
        db.rollback()
        cur.close()
        return jsonify({'error': str(e)}), 400


@app.route('/api/evaluation-details/<int:evaluation_id>', methods=['GET'])
def get_evaluation_details(evaluation_id):
    """Get detailed results for an evaluation."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        SELECT question_number, tour_number, question_text, correct_answer, llm_answer, is_correct
        FROM evaluation_details
        WHERE evaluation_id = %s
        ORDER BY tour_number, question_number
    ''', (evaluation_id,))
    details = []
    for row in cur.fetchall():
        details.append({
            'question_number': row[0],
            'tour_number': row[1],
            'question_text': row[2],
            'correct_answer': row[3],
            'llm_answer': row[4],
            'is_correct': row[5]
        })
    cur.close()
    return jsonify(details)


@app.route('/api/evaluation-results/<int:prompt_id>', methods=['GET'])
def get_evaluation_results(prompt_id):
    """Get recent evaluation results for a prompt."""
    db = get_db()
    cur = db.cursor()
    cur.execute('''
        SELECT id, pack_id, pack_title, difficulty, model, total_correct, total_questions, tour_results, created_at
        FROM evaluation_results
        WHERE prompt_id = %s
        ORDER BY created_at DESC
        LIMIT 10
    ''', (prompt_id,))
    results = []
    for row in cur.fetchall():
        results.append({
            'id': row[0],
            'pack_id': row[1],
            'pack_title': row[2],
            'difficulty': row[3],
            'model': row[4],
            'total_correct': row[5],
            'total_questions': row[6],
            'tour_results': row[7],
            'created_at': row[8].strftime('%d.%m.%Y %H:%M')
        })
    cur.close()
    return jsonify(results)


@app.route('/prompts')
def prompts_page():
    """Manage prompts."""
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT id, name, content, created_at, updated_at FROM prompts ORDER BY id')
    prompts = cur.fetchall()
    cur.close()
    return render_template('prompts.html', prompts=prompts, active_tab='prompts')


@app.route('/api/prompts', methods=['GET'])
def get_prompts():
    """Get all prompts."""
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT id, name, content FROM prompts ORDER BY id')
    prompts = [{'id': p[0], 'name': p[1], 'content': p[2]} for p in cur.fetchall()]
    cur.close()
    return jsonify(prompts)


@app.route('/api/prompts', methods=['POST'])
def create_prompt():
    """Create a new prompt."""
    data = request.get_json()
    name = data.get('name', '').strip()
    content = data.get('content', '').strip()

    if not name or not content:
        return jsonify({'error': 'Name and content are required'}), 400

    db = get_db()
    cur = db.cursor()
    try:
        cur.execute('INSERT INTO prompts (name, content) VALUES (%s, %s) RETURNING id',
                   (name, content))
        prompt_id = cur.fetchone()[0]
        db.commit()
        cur.close()
        return jsonify({'id': prompt_id, 'name': name, 'content': content})
    except Exception as e:
        db.rollback()
        cur.close()
        return jsonify({'error': str(e)}), 400


@app.route('/api/prompts/<int:prompt_id>', methods=['PUT'])
def update_prompt(prompt_id):
    """Update an existing prompt."""
    data = request.get_json()
    name = data.get('name', '').strip()
    content = data.get('content', '').strip()

    if not name or not content:
        return jsonify({'error': 'Name and content are required'}), 400

    db = get_db()
    cur = db.cursor()
    try:
        cur.execute('''UPDATE prompts SET name = %s, content = %s, updated_at = CURRENT_TIMESTAMP
                      WHERE id = %s''', (name, content, prompt_id))
        db.commit()
        cur.close()
        return jsonify({'id': prompt_id, 'name': name, 'content': content})
    except Exception as e:
        db.rollback()
        cur.close()
        return jsonify({'error': str(e)}), 400


@app.route('/api/prompts/<int:prompt_id>', methods=['DELETE'])
def delete_prompt(prompt_id):
    """Delete a prompt."""
    db = get_db()
    cur = db.cursor()
    cur.execute('DELETE FROM prompts WHERE id = %s', (prompt_id,))
    db.commit()
    cur.close()
    return jsonify({'success': True})


MODELS = {
    'haiku': 'claude-haiku-4-5-20251001',
    'sonnet': 'claude-sonnet-4-5-20250929',
    'opus': 'claude-opus-4-5-20251101',
}

DEFAULT_PROMPT = """Ты — эксперт по игре "Что? Где? Когда?" (ЧГК). Тебе будет дан вопрос из этой игры.

Твоя задача — дать ответ на вопрос. Правила:
1. Отвечай ТОЛЬКО самим ответом, без пояснений и рассуждений.
2. Ответ должен быть кратким — обычно одно слово или короткая фраза.
3. Если в вопросе указан конкретный формат ответа (например, "Назовите имя и фамилию" или "Напишите это слово"), следуй этому формату.
4. Если вопрос содержит пропуски (отмечены как [...] или ПРОПУСК), назови то, что должно стоять на месте пропуска.
5. Не добавляй ничего лишнего — только ответ."""


def get_prompt_content(prompt_id):
    """Get prompt content by ID from database."""
    if not prompt_id:
        return DEFAULT_PROMPT
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT content FROM prompts WHERE id = %s', (prompt_id,))
    result = cur.fetchone()
    cur.close()
    return result[0] if result else DEFAULT_PROMPT


def ask_model(model_id, full_question, system_prompt):
    """Send question to a specific model and return the answer."""
    message = anthropic_client.messages.create(
        model=model_id,
        max_tokens=256,
        system=system_prompt,
        messages=[
            {"role": "user", "content": full_question}
        ]
    )
    return message.content[0].text.strip()


@app.route('/api/answer', methods=['POST'])
def answer_question():
    """Use Claude to answer a What? Where? When? question."""
    data = request.get_json()
    question_text = data.get('question', '')
    razdatka = data.get('razdatka', '')
    model_key = data.get('model', 'haiku')
    prompt_id = data.get('prompt_id')

    if not question_text:
        return jsonify({'error': 'No question provided'}), 400

    # Get system prompt from DB
    system_prompt = get_prompt_content(prompt_id)

    # Build the question
    prompt_parts = []
    if razdatka:
        prompt_parts.append(f"Раздаточный материал:\n{razdatka}\n")
    prompt_parts.append(f"Вопрос:\n{question_text}")
    full_question = "\n".join(prompt_parts)

    try:
        if model_key == 'all':
            # Query all models
            answers = {}
            for name, model_id in MODELS.items():
                try:
                    answers[name] = ask_model(model_id, full_question, system_prompt)
                except Exception as e:
                    answers[name] = f"[ошибка: {str(e)[:50]}]"
            return jsonify({'answers': answers})
        else:
            # Query single model
            model_id = MODELS.get(model_key, MODELS['haiku'])
            answer = ask_model(model_id, full_question, system_prompt)
            return jsonify({'answer': answer})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


EVALUATION_PROMPT = """Ты — судья игры "Что? Где? Когда?". Твоя задача — определить, засчитывается ли ответ команды.

Критерии зачёта ответа (по правилам ЧГК):

ОТВЕТ ЗАСЧИТЫВАЕТСЯ, если он:
1. Совпадает с авторским ответом или соответствует критериям зачёта
2. Отличается только грамматически (падеж, число, порядок слов) при сохранении смысла
3. Содержит орфографические ошибки или сокращения, но остаётся однозначным
4. Включает правильный ответ плюс дополнительную верную информацию
5. Указывает на тот же объект/понятие с достаточной точностью (синоним, перифраз)
6. Называет другой объект, который так же хорошо соответствует всем условиям вопроса

ОТВЕТ НЕ ЗАСЧИТЫВАЕТСЯ, если он:
1. Хуже соответствует условиям вопроса, чем авторский ответ
2. Содержит фактически неверную дополнительную информацию
3. Просто повторяет очевидную информацию из вопроса
4. Требует нестандартной интерпретации для признания верным
5. Неоднозначен и допускает неверное толкование
6. Недостаточно точен (например, только фамилия, когда требуется полное имя)

Проанализируй данные и ответь ТОЛЬКО одним словом: CORRECT или INCORRECT"""


@app.route('/api/evaluate', methods=['POST'])
def evaluate_answer():
    """Evaluate if LLM answer matches the correct answer."""
    data = request.get_json()
    question = data.get('question', '')
    correct_answer = data.get('correct_answer', '')
    llm_answer = data.get('llm_answer', '')
    zachet = data.get('zachet', '')  # Accepted alternatives
    comment = data.get('comment', '')
    source = data.get('source', '')

    if not question or not correct_answer or not llm_answer:
        return jsonify({'error': 'Missing required fields'}), 400

    # Build evaluation request
    eval_parts = [
        f"ВОПРОС:\n{question}",
        f"\nАВТОРСКИЙ ОТВЕТ:\n{correct_answer}"
    ]
    if zachet:
        eval_parts.append(f"\nЗАЧЁТ (допустимые варианты):\n{zachet}")
    if comment:
        eval_parts.append(f"\nКОММЕНТАРИЙ:\n{comment}")
    if source:
        eval_parts.append(f"\nИСТОЧНИК:\n{source}")
    eval_parts.append(f"\nОТВЕТ КОМАНДЫ (для проверки):\n{llm_answer}")

    eval_request = "\n".join(eval_parts)

    try:
        message = anthropic_client.messages.create(
            model="claude-sonnet-4-5-20250929",
            max_tokens=10,
            system=EVALUATION_PROMPT,
            messages=[
                {"role": "user", "content": eval_request}
            ]
        )
        result = message.content[0].text.strip().upper()
        is_correct = result == "CORRECT"
        return jsonify({'correct': is_correct})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    app.run(debug=True, port=5000)
