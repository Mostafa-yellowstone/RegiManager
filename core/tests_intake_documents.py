from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from core.forms import ClientIntakeForm
from core.intake_documents import apply_license_identity


class LicenseAddressTests(SimpleTestCase):
    def test_license_text_fills_the_street_and_city(self):
        found = apply_license_identity({}, "\n".join([
            "SMITH",
            "JOHN A",
            "123 MAIN STREET APT 4B",
            "BROOKLYN, NY 11201",
            "DOB 01/03/2002",
            "SEX M",
        ]))
        self.assertEqual(found["building_no"], "123")
        self.assertEqual(found["street_address"], "Main Street")
        self.assertEqual(found["apartment"], "APT 4B")
        self.assertEqual(found["city"], "Brooklyn")
        self.assertEqual(found["state"], "NY")
        self.assertEqual(found["zip_code"], "11201")
        self.assertEqual(found["county"], "Kings")
        self.assertEqual(found["dob"], "2002-01-03")
        self.assertEqual(found["gender"], "male")


class DocumentIntakeContactTests(SimpleTestCase):
    def test_document_intake_requires_source_email_and_phone(self):
        form = ClientIntakeForm(data={
            "document_intake": "1",
            "first_name": "Ann",
            "last_name": "Lee",
            "gender": "female",
            "dob": "2000-01-02",
            "vin": "1HGBH41JXMN109186",
            "vehicle_type": "passenger",
            "fuel_type": "gas",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("source", form.errors)
        self.assertIn("email", form.errors)
        self.assertIn("phone_number", form.errors)

    def test_document_intake_accepts_the_three_contact_fields(self):
        photo = SimpleUploadedFile("license.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg")
        title = SimpleUploadedFile("title.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg")
        form = ClientIntakeForm(
            data={
                "document_intake": "1",
                "first_name": "Ann",
                "last_name": "Lee",
                "gender": "female",
                "dob": "2000-01-02",
                "vin": "1HGBH41JXMN109186",
                "source": "walk_in",
                "email": "ann@example.com",
                "phone_number": "(718) 555-0100",
                "vehicle_type": "passenger",
                "fuel_type": "gas",
            },
            files={"driver_license_image": photo, "title_image": title},
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_typed_vin_does_not_need_a_title_photo(self):
        photo = SimpleUploadedFile("license.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg")
        form = ClientIntakeForm(
            data={
                "document_intake": "1",
                "vin_manual": "1",
                "first_name": "Ann",
                "last_name": "Lee",
                "gender": "female",
                "dob": "2000-01-02",
                "vin": "1HGBH41JXMN109186",
                "source": "walk_in",
                "email": "ann@example.com",
                "phone_number": "(718) 555-0100",
                "vehicle_type": "passenger",
                "fuel_type": "gas",
            },
            files={"driver_license_image": photo},
        )
        self.assertTrue(form.is_valid(), form.errors)
