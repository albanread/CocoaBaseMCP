#!/usr/bin/env python3
"""Derived: the CLASS a method returns, where that is knowable.

`method_ret_kind` says a result is an object; this says WHICH object, which is
the difference between `[textView textStorage]` being an `id` and being an
`NSTextStorage`. Two sources, and neither is the method's own encoding --
`method_getTypeEncoding` gives a bare `@` for every object in the system,
which is why this looked impossible at first.

  property    A property's attribute string is the one place the live runtime
              records a class: `T@"NSTextStorage"`, not `@`. A property is
              read by a selector -- its name, or the `G` attribute when it has
              a custom getter -- so a getter's return class is simply known.
              This is ~30% of every object-returning instance method, and it
              is the modern Cocoa surface: `view.window`, `view.superview`,
              `textView.textStorage`, `app.mainWindow`.

  instancetype  `+alloc`, `+new` and every `-init...` answer the receiver's
              own class. That is a language rule rather than a lookup, and it
              covers the entire construction idiom. Deliberately NOT extended
              to `copy`/`mutableCopy`, which may legitimately answer a
              different class -- `[@"x" mutableCopy]` is an NSMutableString.

              These rows carry the sentinel `@self` rather than a class name,
              and the distinction is not pedantic: `alloc` is DECLARED on
              NSObject, so a lookup that walks the superclass chain -- which
              is how every consumer resolves an inherited method -- would find
              NSObject's row and answer that `[NSString alloc]` is an
              NSObject. It is an NSString. The receiver is the answer, and
              only the caller knows the receiver.

`source` is recorded so a consumer can decide how much to trust a row, and so
a later source (parsing the SDK headers with clang, the only way to get the
remaining ~70%) can be added without ambiguity.

Re-runnable: reads rt_properties / rt_methods, writes only method_ret_class.
"""
import os
import re
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS method_ret_class (
  class      TEXT NOT NULL,
  selector   TEXT NOT NULL,
  is_class   INTEGER NOT NULL,
  ret_class  TEXT NOT NULL,     -- a class name, or '@self' -- see below
  source     TEXT NOT NULL,      -- 'property' | 'instancetype'
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_method_ret_class_sel ON method_ret_class(selector);
"""

# `-init`, `-initWith...`, but not `-initialize` or `-initialized`: the rule is
# about the init FAMILY, which is `init` followed by nothing or a capital.
_INIT_RE = re.compile(r"^init($|[A-Z_])")


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM method_ret_class")
    cur = conn.cursor()
    wcur = conn.cursor()
    rows = []

    # 1. Property getters, which carry the class the runtime knows.
    for cls, getter, is_class, ret in cur.execute(
        "SELECT class, getter, is_class, type_class FROM rt_properties "
        "WHERE type_class IS NOT NULL AND getter IS NOT NULL"
    ):
        rows.append((cls, getter, is_class, ret, "property"))

    # 2. The instancetype family, which answers the receiver's own class.
    for cls, sel, is_class in cur.execute(
        "SELECT class, selector, is_class FROM rt_methods "
        "WHERE selector = 'alloc' OR selector = 'new' OR selector LIKE 'init%'"
    ):
        if is_class and sel in ("alloc", "new"):
            rows.append((cls, sel, is_class, "@self", "instancetype"))
        elif not is_class and _INIT_RE.match(sel):
            rows.append((cls, sel, is_class, "@self", "instancetype"))

    # A property getter wins over the convention if both somehow fire: it is a
    # lookup rather than a rule, so it is the more specific answer.
    rows.sort(key=lambda r: r[4] != "property")
    wcur.executemany(
        "INSERT OR IGNORE INTO method_ret_class VALUES(?,?,?,?,?)", rows
    )
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM method_ret_class").fetchone()[0]


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived method_ret_class: {n} methods")
    conn.close()


if __name__ == "__main__":
    main()
