
import os
import base64
import json
from pywebpush import webpush, WebPushException
import psycopg
from psycopg.rows import dict_row
from psycopg.errors import UniqueViolation
from functools import wraps
from datetime import timedelta

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, abort, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

if not DATABASE_URL:
    raise RuntimeError(
        "Не задана переменная DATABASE_URL в настройках Environment на Render."
    )

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

app = Flask(__name__)
app.permanent_session_lifetime = timedelta(days=30)
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.secret_key = os.environ.get(
    "SECRET_KEY",
    "change-this-secret-key-before-deploying"
)

CATEGORIES = [
    "Все товары",
    "Парфюмерия",
    "Духи",
    "Туалетная вода",
    "Одеколон",
    "Косметика",
    "Дезодоранты",
    "Наборы",
    "Распив",
    "Для дома",
    "Ароматы",
    "Пакеты",
]


# ---------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------

def db():
    """Открывает соединение с PostgreSQL."""
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db():
    """Создаёт необходимые таблицы и начальные данные."""
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'customer',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id BIGSERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                brand TEXT DEFAULT '',
                category TEXT NOT NULL,
                description TEXT DEFAULT '',
                price DOUBLE PRECISION NOT NULL DEFAULT 0,
                discount DOUBLE PRECISION NOT NULL DEFAULT 0,
                image_url TEXT DEFAULT '',
                badge TEXT DEFAULT '',
                featured INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1
            )
        """)

        # Дополнительные фотографии товаров.
        con.execute("""
            CREATE TABLE IF NOT EXISTS product_images (
                id BIGSERIAL PRIMARY KEY,
                product_id BIGINT NOT NULL
                    REFERENCES products(id) ON DELETE CASCADE,
                image_url TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0
            )
        """)

        con.execute("""
            ALTER TABLE products
            ADD COLUMN IF NOT EXISTS audience TEXT
            NOT NULL DEFAULT 'Не выбрано'
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS product_variants (
                id BIGSERIAL PRIMARY KEY,
                product_id BIGINT NOT NULL
                    REFERENCES products(id) ON DELETE CASCADE,
                volume TEXT NOT NULL,
                price DOUBLE PRECISION NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE (product_id, volume)
            )
        """)

        # Сохраняем совместимость с уже существующими товарами.
        con.execute("""
            INSERT INTO product_variants (product_id, volume, price)
            SELECT p.id, 'Объём не указан', p.price
            FROM products p
            WHERE NOT EXISTS (
                SELECT 1
                FROM product_variants v
                WHERE v.product_id = p.id
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT REFERENCES users(id),
                customer_name TEXT NOT NULL,
                email TEXT NOT NULL,
                total DOUBLE PRECISION NOT NULL,
                status TEXT DEFAULT 'Новый',
                items TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id BIGSERIAL PRIMARY KEY,
                endpoint TEXT NOT NULL UNIQUE,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        product_count = con.execute(
            "SELECT COUNT(*) AS count FROM products"
        ).fetchone()["count"]

        # Демонстрационные товары добавляются только в пустой каталог.
        if product_count == 0:
            samples = [
                (
                    "Velvet Bloom", "VELLORA EDITION", "Парфюмерия",
                    "Мягкий цветочный аромат с тёплой древесной базой.",
                    4290, 10,
                    "https://images.unsplash.com/photo-1594035910387-fea47794261f?w=900",
                    "БЕСТСЕЛЛЕР", 1
                ),
                (
                    "Noir Essence", "VELLORA EDITION", "Парфюмерия",
                    "Глубокий вечерний аромат с выразительным характером.",
                    5190, 0,
                    "https://images.unsplash.com/photo-1592945403244-b3fbafd7f539?w=900",
                    "НОВИНКА", 1
                ),
                (
                    "Rose Élégance", "VELLORA EDITION", "Духи",
                    "Розовые лепестки, деликатная пудровость и чистый мускус.",
                    3890, 15,
                    "https://images.unsplash.com/photo-1615634260167-c8cdede054de?w=900",
                    "−15%", 1
                ),
                (
                    "Cedar & Amber", "VELLORA EDITION", "Туалетная вода",
                    "Сухой кедр, амбра и спокойный шлейф на каждый день.",
                    3490, 0,
                    "https://images.unsplash.com/photo-1595425970377-c9703cf48b6d?w=900",
                    "", 0
                ),
                (
                    "Soft Musk", "VELLORA EDITION", "Духи",
                    "Чистый мускус и лёгкие цветочные ноты.",
                    2990, 5,
                    "https://images.unsplash.com/photo-1590736969955-71cc94901144?w=900",
                    "ХИТ", 0
                ),
                (
                    "Scent Ritual", "VELLORA HOME", "Для дома",
                    "Аромат для пространства с уютным, ненавязчивым звучанием.",
                    2190, 0,
                    "https://images.unsplash.com/photo-1602874801007-bd458bb1b8b6?w=900",
                    "", 0
                ),
            ]

            with con.cursor() as cur:
                cur.executemany("""
                    INSERT INTO products
                    (name, brand, category, description, price, discount,
                     image_url, badge, featured)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, samples)

        defaults = {
            "site_name": "VELLORA",
            "tagline": "Ароматы, которые становятся частью вас",
            "announcement": (
                "ПОДАРОК К ПЕРВОМУ ЗАКАЗУ · "
                "ДОПОЛНИТЕЛЬНАЯ СКИДКА 5% ПОСЛЕ РЕГИСТРАЦИИ"
            ),
            "accent": "#9b8067",
            "member_discount": "5",
        }

        for key, value in defaults.items():
            con.execute(
                """
                INSERT INTO settings (key, value)
                VALUES (%s, %s)
                ON CONFLICT (key) DO NOTHING
                """,
                (key, value),
            )

        # Администратор создаётся только если такого email ещё нет.
        admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
        admin_password = os.environ.get("ADMIN_PASSWORD", "")

        if admin_email and admin_password:
            found = con.execute(
                "SELECT id FROM users WHERE email = %s",
                (admin_email,),
            ).fetchone()

            if not found:
                con.execute(
                    """
                    INSERT INTO users (name, email, password_hash, role)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        "Администратор",
                        admin_email,
                        generate_password_hash(admin_password),
                        "admin",
                    ),
                )


def setting(key, default=""):
    with db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE key = %s",
            (key,),
        ).fetchone()
    return row["value"] if row else default


# ---------------------------------------------------------------------
# Shared template data
# ---------------------------------------------------------------------

@app.context_processor
def inject_globals():
    user = None

    if session.get("user_id"):
        with db() as con:
            user = con.execute(
                "SELECT id, name, email, role FROM users WHERE id = %s",
                (session["user_id"],),
            ).fetchone()

    try:
        member_discount = float(setting("member_discount", "5"))
    except (TypeError, ValueError):
        member_discount = 5.0

    return {
        "current_user": user,
        "site_name": setting("site_name", "VELLORA"),
        "tagline": setting(
            "tagline", "Ароматы, которые становятся частью вас"
        ),
        "announcement": setting("announcement", ""),
        "member_discount": member_discount,
        "accent_color": setting("accent", "#9b8067"),
        "categories": CATEGORIES,
    }


# ---------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            flash("Войдите в аккаунт, чтобы продолжить.", "info")
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))

        with db() as con:
            user = con.execute(
                "SELECT role FROM users WHERE id = %s",
                (session["user_id"],),
            ).fetchone()

        if not user or user["role"] != "admin":
            abort(403)

        return fn(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------

def get_cart():
    return session.get("cart", {})


def cart_details():
    cart_data = get_cart()

    if not cart_data:
        return [], 0

    variant_ids = []
    for key in cart_data:
        if str(key).startswith("v_") and str(key)[2:].isdigit():
            variant_ids.append(int(str(key)[2:]))

    if not variant_ids:
        return [], 0

    placeholders = ",".join(["%s"] * len(variant_ids))

    with db() as con:
        variants = con.execute(
            f"""
            SELECT
                v.id AS variant_id,
                v.volume,
                v.price AS variant_price,
                p.*
            FROM product_variants v
            JOIN products p ON p.id = v.product_id
            WHERE v.active = 1
              AND p.active = 1
              AND v.id IN ({placeholders})
            """,
            variant_ids,
        ).fetchall()

    items = []
    subtotal = 0

    for variant in variants:
        key = f"v_{variant['variant_id']}"

        try:
            quantity = int(cart_data.get(key, 1))
        except (TypeError, ValueError):
            quantity = 1

        quantity = max(1, min(20, quantity))

        price = float(variant["variant_price"]) * (
            1 - float(variant["discount"]) / 100
        )

        line_total = price * quantity
        subtotal += line_total

        items.append({
            "product": variant,
            "variant_id": variant["variant_id"],
            "volume": variant["volume"],
            "qty": quantity,
            "unit_price": price,
            "line": line_total,
        })

    return items, subtotal


def add_variants_to_products(products):
    product_ids = [p["id"] for p in products]

    if not product_ids:
        return products

    with db() as con:
        variants = con.execute(
            """
            SELECT id, product_id, volume, price
            FROM product_variants
            WHERE active = 1
              AND product_id = ANY(%s)
            ORDER BY id
            """,
            (product_ids,),
        ).fetchall()

    for product in products:
        product["variants"] = [
            v for v in variants
            if v["product_id"] == product["id"]
        ]

    return products


# ---------------------------------------------------------------------
# Product images
# ---------------------------------------------------------------------

def add_images_to_products(products):
    """Добавляет основное и дополнительные фото к товарам."""
    product_ids = [p["id"] for p in products]

    if not product_ids:
        return products

    with db() as con:
        extra_images = con.execute(
            """
            SELECT product_id, image_url
            FROM product_images
            WHERE product_id = ANY(%s)
            ORDER BY sort_order, id
            """,
            (product_ids,),
        ).fetchall()

    images_by_product = {}

    for image in extra_images:
        images_by_product.setdefault(
            image["product_id"], []
        ).append(image["image_url"])

    for product in products:
        images = []
        main_image = product.get("image_url")

        if main_image:
            images.append(main_image)

        for image_url in images_by_product.get(product["id"], []):
            if image_url and image_url not in images:
                images.append(image_url)

        product["images"] = images

    return products


# ---------------------------------------------------------------------
# Storefront
# ---------------------------------------------------------------------

@app.route("/")
def index():
    with db() as con:
        featured = con.execute("""
            SELECT * FROM products
            WHERE active = 1
            ORDER BY featured DESC, id DESC
            LIMIT 8
        """).fetchall()

        new_products = con.execute("""
            SELECT * FROM products
            WHERE active = 1
            ORDER BY id DESC
            LIMIT 4
        """).fetchall()

        featured = add_variants_to_products(featured)

    featured = add_images_to_products(featured)

    new_products = add_variants_to_products(new_products)
    new_products = add_images_to_products(new_products)

    return render_template(
        "index.html",
        featured=featured,
        new_products=new_products,
    )


@app.route("/catalog")
def catalog():
    category = request.args.get("category", "Все товары")
    audience = request.args.get("audience", "Все")
    query = request.args.get("q", "").strip()
    sort = request.args.get("sort", "popular")

    audiences = ["Все", "Для него", "Для неё", "Унисекс"]

    if audience not in audiences:
        audience = "Все"

    sql = "SELECT * FROM products WHERE active = 1"
    args = []

    if category and category != "Все товары":
        sql += " AND category = %s"
        args.append(category)

    if audience != "Все":
        sql += " AND audience = %s"
        args.append(audience)

    if query:
        sql += """
            AND (
                name ILIKE %s
                OR brand ILIKE %s
                OR description ILIKE %s
            )
        """
        args.extend([f"%{query}%"] * 3)

    if sort == "price_up":
        sql += " ORDER BY price ASC"
    elif sort == "price_down":
        sql += " ORDER BY price DESC"
    else:
        sql += " ORDER BY featured DESC, id DESC"

    with db() as con:
        products = con.execute(sql, args).fetchall()

    products = add_variants_to_products(products)
    products = add_images_to_products(products)

    return render_template(
        "catalog.html",
        products=products,
        categories=CATEGORIES,
        selected_category=category,
        audiences=audiences,
        selected_audience=audience,
        q=query,
        sort=sort,
    )


@app.route("/product/<int:product_id>")
def product_detail(product_id):
    with db() as con:
        product = con.execute(
            """
            SELECT * FROM products
            WHERE id = %s AND active = 1
            """,
            (product_id,),
        ).fetchone()

        variants = con.execute(
            """
            SELECT id, volume, price
            FROM product_variants
            WHERE product_id = %s AND active = 1
            ORDER BY id
            """,
            (product_id,),
        ).fetchall()

        extra_images = (
            con.execute(
                """
                SELECT image_url
                FROM product_images
                WHERE product_id = %s
                ORDER BY sort_order, id
                """,
                (product_id,),
            ).fetchall()
            if product else []
        )

    if not product:
        abort(404)

    images = []
    if product.get("image_url"):
        images.append(product["image_url"])

    for image in extra_images:
        if image["image_url"] and image["image_url"] not in images:
            images.append(image["image_url"])

    product["images"] = images

    return render_template(
        "product.html",
        product=product,
        variants=variants,
    )


# ---------------------------------------------------------------------
# Cart routes
# ---------------------------------------------------------------------

@app.post("/cart/add/<int:product_id>")
def add_to_cart(product_id):
    variant_id = request.form.get("variant_id")

    try:
        variant_id = int(variant_id)
        requested_qty = int(request.form.get("qty", 1))
    except (TypeError, ValueError):
        flash("Выберите объём товара.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    requested_qty = max(1, min(20, requested_qty))

    with db() as con:
        variant = con.execute(
            """
            SELECT v.id
            FROM product_variants v
            JOIN products p ON p.id = v.product_id
            WHERE v.id = %s
              AND v.product_id = %s
              AND v.active = 1
              AND p.active = 1
            """,
            (variant_id, product_id),
        ).fetchone()

    if not variant:
        flash("Выбранный объём недоступен.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    cart_data = get_cart()
    key = f"v_{variant_id}"

    try:
        current_qty = int(cart_data.get(key, 0))
    except (TypeError, ValueError):
        current_qty = 0

    cart_data[key] = min(20, current_qty + requested_qty)
    session["cart"] = cart_data

    flash("Добавили в корзину.", "success")
    return redirect(url_for("cart"))


@app.post("/cart/update")
def update_cart():
    cart_data = get_cart()

    for key in list(cart_data.keys()):
        if not str(key).startswith("v_"):
            continue

        if not str(key)[2:].isdigit():
            continue

        field_name = f"qty_{key}"

        try:
            quantity = int(request.form.get(field_name, 0))
        except (TypeError, ValueError):
            quantity = 0

        if quantity <= 0:
            cart_data.pop(key, None)
        else:
            cart_data[key] = min(20, quantity)

    session["cart"] = cart_data
    flash("Корзина обновлена.", "success")

    return redirect(url_for("cart"))


@app.route("/cart")
def cart():
    items, subtotal = cart_details()

    try:
        customer_discount = float(
            setting("member_discount", "5")
        )
        customer_discount = max(0, min(100, customer_discount))
    except (TypeError, ValueError):
        customer_discount = 5.0

    total = subtotal * (1 - customer_discount / 100)

    return render_template(
        "cart.html",
        items=items,
        subtotal=subtotal,
        customer_discount=customer_discount,
        total=total,
    )


def send_push_notification(order_id, customer_name, total):
    private_key = os.environ.get("VAPID_PRIVATE_KEY")
    public_key = os.environ.get("VAPID_PUBLIC_KEY")
    subject = os.environ.get("VAPID_CLAIMS_SUBJECT")

    if not private_key or not public_key or not subject:
        print("VELLORA PUSH: не настроены VAPID-переменные.")
        return

    try:
        private_pem = base64.b64decode(private_key)

        with db() as con:
            subscriptions = con.execute(
                "SELECT id, endpoint, p256dh, auth FROM push_subscriptions"
            ).fetchall()

        for sub in subscriptions:
            subscription_info = {
                "endpoint": sub["endpoint"],
                "keys": {
                    "p256dh": sub["p256dh"],
                    "auth": sub["auth"],
                },
            }

            try:
                webpush(
                    subscription_info=subscription_info,
                    data=json.dumps({
                        "title": "Новый заказ в VELLORA!",
                        "body": (
                            f"Заказ №{order_id} от {customer_name}. "
                            f"Сумма: {total:.0f} ₽"
                        ),
                        "url": "/admin/orders",
                    }),
                    vapid_private_key=private_pem,
                    vapid_claims={"sub": subject},
                )

            except WebPushException as error:
                response = getattr(error, "response", None)
                status_code = getattr(response, "status_code", None)

                if status_code in (404, 410):
                    with db() as con:
                        con.execute(
                            "DELETE FROM push_subscriptions WHERE id = %s",
                            (sub["id"],),
                        )

                print("VELLORA PUSH:", error)

    except Exception as error:
        print("VELLORA PUSH ERROR:", error)


@app.post("/checkout")
@login_required
def checkout():
    items, subtotal = cart_details()

    if not items:
        flash("Корзина пока пуста.", "info")
        return redirect(url_for("catalog"))

    try:
        discount = float(setting("member_discount", "5"))
        discount = max(0, min(100, discount))
    except (TypeError, ValueError):
        discount = 5.0

    total = subtotal * (1 - discount / 100)

    with db() as con:
        user = con.execute(
            "SELECT * FROM users WHERE id = %s",
            (session["user_id"],),
        ).fetchone()

        if not user:
            session.clear()
            flash("Войдите в аккаунт ещё раз.", "info")
            return redirect(url_for("login"))

        summary = " | ".join(
            (
                f'{item["product"]["name"]} — '
                f'{item["volume"]} — '
                f'{item["qty"]} шт. × '
                f'{item["unit_price"]:.0f} ₽'
            )
            for item in items
        )

        order = con.execute(
            """
            INSERT INTO orders
            (user_id, customer_name, email, total, items)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                user["id"],
                user["name"],
                user["email"],
                total,
                summary,
            ),
        ).fetchone()

    session["cart"] = {}

    send_push_notification(
        order["id"],
        user["name"],
        total,
    )

    flash(
        "Заказ оформлен в демо-режиме. "
        "Подключите платёжную систему и доставку перед запуском продаж.",
        "success",
    )
    return redirect(url_for("account"))


# ---------------------------------------------------------------------
# Registration and login
# ---------------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or len(password) < 10:
            flash(
                "Укажите имя, почту и пароль не короче 10 символов.",
                "error",
            )
        else:
            try:
                with db() as con:
                    cursor = con.execute(
                        """
                        INSERT INTO users
                        (name, email, password_hash, role)
                        VALUES (%s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            name,
                            email,
                            generate_password_hash(password),
                            "customer",
                        ),
                    )
                    session["user_id"] = cursor.fetchone()["id"]

                flash(
                    "Аккаунт создан! Ваша дополнительная скидка — "
                    f'{setting("member_discount", "5")}%.',
                    "success",
                )
                return redirect(url_for("account"))

            except UniqueViolation:
                flash(
                    "Аккаунт с такой почтой уже существует.",
                    "error",
                )

    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with db() as con:
            user = con.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,),
            ).fetchone()

        if user and check_password_hash(
            user["password_hash"], password
        ):
            session["user_id"] = user["id"]
            session.permanent = True

            next_url = request.args.get("next", "")
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)

            if user["role"] == "admin":
                return redirect(url_for("admin"))

            return redirect(url_for("account"))

        flash("Неверная почта или пароль.", "error")

    return render_template("auth.html", mode="login")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


# ---------------------------------------------------------------------
# Customer account
# ---------------------------------------------------------------------

@app.route("/account")
@login_required
def account():
    with db() as con:
        user = con.execute(
            "SELECT * FROM users WHERE id = %s",
            (session["user_id"],),
        ).fetchone()

        orders = con.execute(
            """
            SELECT * FROM orders
            WHERE user_id = %s
            ORDER BY id DESC
            """,
            (session["user_id"],),
        ).fetchall()

    if not user:
        session.clear()
        return redirect(url_for("login"))

    return render_template(
        "account.html",
        user=user,
        orders=orders,
    )


# ---------------------------------------------------------------------
# Admin panel
# ---------------------------------------------------------------------

@app.route("/admin")
@admin_required
def admin():
    with db() as con:
        products = con.execute(
            "SELECT * FROM products ORDER BY id DESC"
        ).fetchall()

        orders = con.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT 30"
        ).fetchall()

        customers = con.execute(
            """
            SELECT COUNT(*) AS count
            FROM users
            WHERE role = 'customer'
            """
        ).fetchone()["count"]

        new_orders_count = con.execute(
            """
            SELECT COUNT(*) AS count
            FROM orders
            WHERE status = 'Новый'
            """
        ).fetchone()["count"]

    return render_template(
        "admin.html",
        products=products,
        orders=orders,
        customers=customers,
        new_orders_count=new_orders_count,
    )


@app.route("/admin/product/new", methods=["GET", "POST"])
@app.route(
    "/admin/product/<int:product_id>/edit",
    methods=["GET", "POST"],
)
@admin_required
def edit_product(product_id=None):
    # Загружаем товар и его действующие объёмы.
    with db() as con:
        product = (
            con.execute(
                "SELECT * FROM products WHERE id = %s",
                (product_id,),
            ).fetchone()
            if product_id else None
        )

        variants = (
            con.execute(
                """
                SELECT * FROM product_variants
                WHERE product_id = %s AND active = 1
                ORDER BY id
                """,
                (product_id,),
            ).fetchall()
            if product_id else []
        )

        # Загружаем дополнительные фотографии товара.
        extra_images = (
            con.execute(
                """
                SELECT image_url
                FROM product_images
                WHERE product_id = %s
                ORDER BY sort_order, id
                """,
                (product_id,),
            ).fetchall()
            if product_id else []
        )

    extra_image_urls = "\n".join(
        image["image_url"] for image in extra_images
    )

    if request.method == "POST":
        # Получаем дополнительные ссылки из формы.
        raw_extra_image_urls = request.form.get(
            "extra_image_urls", ""
        )

        # Убираем пустые строки и повторяющиеся ссылки.
        extra_image_urls_list = []
        seen_image_urls = set()

        for line in raw_extra_image_urls.splitlines():
            image_url = line.strip()

            if image_url and image_url not in seen_image_urls:
                extra_image_urls_list.append(image_url)
                seen_image_urls.add(image_url)

        extra_image_urls = "\n".join(extra_image_urls_list)

        try:
            discount = max(
                0,
                min(90, float(request.form.get("discount", 0) or 0)),
            )

            volumes = request.form.getlist("variant_volume")
            prices = request.form.getlist("variant_price")
            new_variants = []

            for volume, variant_price in zip(volumes, prices):
                volume = volume.strip()

                if not volume:
                    continue

                variant_price = float(variant_price)

                if variant_price < 0:
                    raise ValueError

                new_variants.append((volume, variant_price))

            if not new_variants:
                old_price = max(
                    0,
                    float(request.form.get("price", 0) or 0),
                )
                new_variants = [("Объём не указан", old_price)]

            if len({v[0] for v in new_variants}) != len(new_variants):
                raise ValueError

            price = min(v[1] for v in new_variants)

        except (TypeError, ValueError):
            flash("Проверьте объёмы и цены.", "error")

            return render_template(
                "product_form.html",
                product=product,
                variants=variants,
                categories=CATEGORIES,
                extra_image_urls=extra_image_urls,
            )

        audience = request.form.get("audience", "Не выбрано")

        if audience not in (
            "Не выбрано",
            "Для него",
            "Для неё",
            "Унисекс",
        ):
            audience = "Не выбрано"

        data = (
            request.form.get("name", "").strip(),
            request.form.get("brand", "").strip(),
            request.form.get("category", CATEGORIES[1]),
            audience,
            request.form.get("description", "").strip(),
            price,
            discount,
            request.form.get("image_url", "").strip(),
            request.form.get("badge", "").strip(),
            1 if request.form.get("featured") else 0,
            1 if request.form.get("active") else 0,
        )

        if not data[0]:
            flash("Название товара обязательно.", "error")

            return render_template(
                "product_form.html",
                product=product,
                variants=variants,
                categories=CATEGORIES,
                extra_image_urls=extra_image_urls,
            )

        with db() as con:
            if product_id:
                con.execute(
                    """
                    UPDATE products
                    SET name = %s,
                        brand = %s,
                        category = %s,
                        audience = %s,
                        description = %s,
                        price = %s,
                        discount = %s,
                        image_url = %s,
                        badge = %s,
                        featured = %s,
                        active = %s
                    WHERE id = %s
                    """,
                    data + (product_id,),
                )

                saved_product_id = product_id

            else:
                saved_product_id = con.execute(
                    """
                    INSERT INTO products
                    (name, brand, category, audience, description,
                     price, discount, image_url, badge, featured, active)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    data,
                ).fetchone()["id"]

            # Обновляем варианты объёмов, сохраняя прежнюю логику.
            con.execute(
                """
                UPDATE product_variants
                SET active = 0
                WHERE product_id = %s
                """,
                (saved_product_id,),
            )

            for volume, variant_price in new_variants:
                con.execute(
                    """
                    INSERT INTO product_variants
                        (product_id, volume, price, active)
                    VALUES (%s, %s, %s, 1)
                    ON CONFLICT (product_id, volume)
                    DO UPDATE SET
                        price = EXCLUDED.price,
                        active = 1
                    """,
                    (saved_product_id, volume, variant_price),
                )

            # Обновляем только дополнительные фотографии этого товара.
            con.execute(
                """
                DELETE FROM product_images
                WHERE product_id = %s
                """,
                (saved_product_id,),
            )

            # Записываем новые ссылки в указанном порядке.
            for sort_order, image_url in enumerate(
                extra_image_urls_list
            ):
                con.execute(
                    """
                    INSERT INTO product_images
                        (product_id, image_url, sort_order)
                    VALUES (%s, %s, %s)
                    """,
                    (
                        saved_product_id,
                        image_url,
                        sort_order,
                    ),
                )

        flash(
            "Товар, объёмы и фотографии сохранены.",
            "success",
        )
        return redirect(url_for("admin"))

    return render_template(
        "product_form.html",
        product=product,
        variants=variants,
        categories=CATEGORIES,
        extra_image_urls=extra_image_urls,
    )


@app.post("/admin/product/<int:product_id>/delete")
@admin_required
def delete_product(product_id):
    with db() as con:
        con.execute(
            "DELETE FROM products WHERE id = %s",
            (product_id,),
        )

    flash("Товар удалён.", "success")
    return redirect(url_for("admin"))


@app.post("/admin/product/<int:product_id>/toggle")
@admin_required
def toggle_product(product_id):
    field = request.form.get("field")
    value = request.form.get("value")

    if field not in ("featured", "active") or value not in ("0", "1"):
        flash("Некорректные настройки товара.", "error")
        return redirect(url_for("admin"))

    with db() as con:
        con.execute(
            f"UPDATE products SET {field} = %s WHERE id = %s",
            (int(value), product_id),
        )

    flash("Настройки товара обновлены.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    keys = [
        "site_name",
        "tagline",
        "announcement",
        "accent",
        "member_discount",
    ]

    if request.method == "POST":
        values = {
            key: request.form.get(key, "").strip()
            for key in keys
        }

        try:
            values["member_discount"] = str(
                max(0, min(50, float(values["member_discount"])))
            )
        except (TypeError, ValueError):
            values["member_discount"] = "5"

        with db() as con:
            for key, value in values.items():
                con.execute(
                    """
                    INSERT INTO settings (key, value)
                    VALUES (%s, %s)
                    ON CONFLICT (key)
                    DO UPDATE SET value = EXCLUDED.value
                    """,
                    (key, value),
                )

        flash("Настройки магазина обновлены.", "success")
        return redirect(url_for("admin_settings"))

    return render_template("settings.html")


@app.post("/admin/order/<int:order_id>/status")
@admin_required
def update_order(order_id):
    status = request.form.get("status", "Новый")

    allowed_statuses = [
        "Новый",
        "В обработке",
        "Отправлен",
        "Завершён",
        "Отменён",
    ]

    if status not in allowed_statuses:
        abort(400)

    with db() as con:
        con.execute(
            "UPDATE orders SET status = %s WHERE id = %s",
            (status, order_id),
        )

    return redirect(url_for("admin"))


# ---------------------------------------------------------------------
# Error pages
# ---------------------------------------------------------------------

@app.route("/admin/orders")
@admin_required
def admin_orders():
    with db() as con:
        orders = con.execute(
            """
            SELECT *
            FROM orders
            ORDER BY id DESC
            """
        ).fetchall()

        new_orders_count = con.execute(
            """
            SELECT COUNT(*) AS count
            FROM orders
            WHERE status = 'Новый'
            """
        ).fetchone()["count"]

    return render_template(
        "admin_orders.html",
        orders=orders,
        new_orders_count=new_orders_count,
    )


@app.route("/admin/orders/check")
@admin_required
def check_new_orders():
    with db() as con:
        latest = con.execute(
            """
            SELECT id, customer_name, total
            FROM orders
            WHERE status = 'Новый'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

    return jsonify({
        "latest": latest,
    })


@app.route("/admin/push/subscribe", methods=["POST"])
@admin_required
def save_push_subscription():
    data = request.get_json(silent=True) or {}

    endpoint = data.get("endpoint")
    keys = data.get("keys") or {}
    p256dh = keys.get("p256dh")
    auth = keys.get("auth")

    if not endpoint or not p256dh or not auth:
        return jsonify({
            "success": False,
            "error": "Некорректная подписка",
        }), 400

    with db() as con:
        con.execute(
            """
            INSERT INTO push_subscriptions (endpoint, p256dh, auth)
            VALUES (%s, %s, %s)
            ON CONFLICT (endpoint)
            DO UPDATE SET
                p256dh = EXCLUDED.p256dh,
                auth = EXCLUDED.auth
            """,
            (endpoint, p256dh, auth),
        )

    return jsonify({"success": True})


@app.route("/sw.js")
def service_worker():
    response = app.send_static_file("sw.js")
    response.headers["Service-Worker-Allowed"] = "/"
    return response


# ---------------------------------------------------------------------

@app.errorhandler(403)
def forbidden(_error):
    return render_template(
        "message.html",
        title="Доступ закрыт",
        message="Эта страница доступна только администратору.",
    ), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template(
        "message.html",
        title="Страница не найдена",
        message="Похоже, такой страницы нет.",
    ), 404


# Инициализация таблиц при запуске Gunicorn.
init_db()


if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG", "0") == "1",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
    )
