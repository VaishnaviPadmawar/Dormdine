import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import connect_database, create_app


class DormDineAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "dormdine-test.sqlite3"
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret-key",
                "DATABASE_PATH": str(self.database_path),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def csrf_token(self):
        with self.client.session_transaction() as session:
            return session["_csrf_token"]

    def create_admin(self):
        with patch("builtins.input", return_value="owner"), patch(
            "app.getpass",
            side_effect=["test-password-123", "test-password-123"],
        ):
            result = self.app.test_cli_runner().invoke(args=["create-admin"])
        self.assertEqual(result.exit_code, 0, result.output)

    def sign_in(self):
        self.client.get("/admin/login")
        response = self.client.post(
            "/admin/login",
            data={
                "_csrf_token": self.csrf_token(),
                "username": "owner",
                "password": "test-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.client.get("/admin")

    def test_public_pages_and_api_use_seeded_database(self):
        home = self.client.get("/")
        hostels = self.client.get("/Hostels.html")
        messes = self.client.get("/Mess.html")
        api = self.client.get("/api/properties?category=hostel")

        self.assertEqual(home.status_code, 200)
        self.assertEqual(hostels.status_code, 200)
        self.assertEqual(messes.status_code, 200)
        self.assertEqual(len(re.findall(b'class="Info_container"', hostels.data)), 4)
        self.assertEqual(len(re.findall(b'class="Info_container"', messes.data)), 8)
        self.assertEqual(len(api.get_json()), 4)
        self.assertEqual(
            self.client.get("/Dhanashreegirlshostel.html").status_code, 200
        )
        self.assertEqual(self.client.get("/InduGirlsHostel.html").status_code, 404)

    def test_listing_pages_have_map_and_click_to_call_links(self):
        home = self.client.get("/").get_data(as_text=True)
        detail = self.client.get(
            "/property/dhanashree-girls-hostel"
        ).get_data(as_text=True)

        self.assertIn("Open in Google Maps", home)
        self.assertIn("maps/search/?api=1&amp;query=Raigad+Nagar%2C+Nanded-431601", detail)
        self.assertIn('href="tel:9654327890"', detail)
        self.assertEqual(
            self.app.jinja_env.filters["telephone_uri"]("+91 (98765) 43210"),
            "+919876543210",
        )

    def test_question_is_saved_privately(self):
        self.client.get("/PostQ.html")
        response = self.client.post(
            "/PostQ.html",
            data={
                "_csrf_token": self.csrf_token(),
                "property_slug": "dhanashree-girls-hostel",
                "name": "A Student",
                "email": "student@example.com",
                "question": "Are shared rooms available this month?",
            },
        )

        self.assertEqual(response.status_code, 302)
        public_detail = self.client.get(
            "/property/dhanashree-girls-hostel"
        ).get_data(as_text=True)
        self.assertNotIn("Are shared rooms available this month?", public_detail)

        database = connect_database(self.database_path)
        try:
            question = database.execute(
                "SELECT question, status FROM questions"
            ).fetchone()
        finally:
            database.close()
        self.assertEqual(question["status"], "new")
        self.assertEqual(question["question"], "Are shared rooms available this month?")

        self.create_admin()
        self.sign_in()
        dashboard = self.client.get("/admin").get_data(as_text=True)
        self.assertIn("student@example.com", dashboard)
        response = self.client.post(
            "/admin/questions/1",
            data={"_csrf_token": self.csrf_token(), "status": "resolved"},
        )
        self.assertEqual(response.status_code, 302)
        database = connect_database(self.database_path)
        try:
            status = database.execute(
                "SELECT status FROM questions WHERE id = 1"
            ).fetchone()["status"]
        finally:
            database.close()
        self.assertEqual(status, "resolved")

    def test_review_requires_admin_approval_before_public_display(self):
        self.client.get("/property/dhanashree-girls-hostel")
        response = self.client.post(
            "/property/dhanashree-girls-hostel/reviews",
            data={
                "_csrf_token": self.csrf_token(),
                "name": "A Student",
                "rating": "5",
                "review_text": "The rooms and facilities were helpful.",
            },
        )
        self.assertEqual(response.status_code, 302)
        detail = self.client.get(
            "/property/dhanashree-girls-hostel"
        ).get_data(as_text=True)
        self.assertNotIn("The rooms and facilities were helpful.", detail)

        self.create_admin()
        self.sign_in()
        dashboard = self.client.get("/admin").get_data(as_text=True)
        self.assertIn("The rooms and facilities were helpful.", dashboard)
        response = self.client.post(
            "/admin/reviews/1",
            data={"_csrf_token": self.csrf_token(), "status": "approved"},
        )
        self.assertEqual(response.status_code, 302)
        approved_detail = self.client.get(
            "/property/dhanashree-girls-hostel"
        ).get_data(as_text=True)
        self.assertIn("The rooms and facilities were helpful.", approved_detail)

    def test_admin_cannot_publish_incomplete_property(self):
        self.create_admin()
        self.sign_in()
        self.client.get("/admin/properties/new")
        response = self.client.post(
            "/admin/properties/new",
            data={
                "_csrf_token": self.csrf_token(),
                "name": "Incomplete Hostel",
                "category": "hostel",
                "published": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("Add an address before publishing.", response.get_data(as_text=True))
        database = connect_database(self.database_path)
        try:
            result = database.execute(
                "SELECT COUNT(*) FROM properties WHERE name = ?",
                ("Incomplete Hostel",),
            ).fetchone()[0]
        finally:
            database.close()
        self.assertEqual(result, 0)

    def test_admin_can_publish_complete_property(self):
        self.create_admin()
        self.sign_in()
        self.client.get("/admin/properties/new")
        response = self.client.post(
            "/admin/properties/new",
            data={
                "_csrf_token": self.csrf_token(),
                "name": "Portfolio Hostel",
                "category": "hostel",
                "address": "Nanded-431601",
                "phone": "9123456789",
                "image_filename": "dhanashree-hostel.jpg",
                "details": "Shared rooms with water and security.",
                "featured": "1",
                "published": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        detail = self.client.get("/property/portfolio-hostel")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Portfolio Hostel", detail.data)
        api = self.client.get("/api/properties?category=hostel").get_json()
        self.assertIn("portfolio-hostel", [place["slug"] for place in api])

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post(
            "/PostQ.html",
            data={
                "property_slug": "dhanashree-girls-hostel",
                "name": "A Student",
                "email": "student@example.com",
                "question": "Are shared rooms available this month?",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_seeded_properties_are_not_recreated_after_admin_deletion(self):
        database = connect_database(self.database_path)
        try:
            database.execute("DELETE FROM properties")
            database.commit()
        finally:
            database.close()

        create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret-key",
                "DATABASE_PATH": str(self.database_path),
            }
        )
        database = connect_database(self.database_path)
        try:
            count = database.execute("SELECT COUNT(*) FROM properties").fetchone()[0]
        finally:
            database.close()
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
