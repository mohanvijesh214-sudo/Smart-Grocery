import pytest
from django.contrib.auth import get_user_model

from grocery.models import HouseholdProfile

User = get_user_model()


@pytest.fixture
def user_factory(db):
    def make_user(email="meera@example.com", password="Password@123", name="Meera"):
        user = User.objects.create_user(
            username=email,
            email=email,
            password=password,
            first_name=name,
        )
        HouseholdProfile.objects.create(user=user, household_name=f"{name}'s Kitchen")
        return user

    return make_user


@pytest.fixture
def household_user(user_factory):
    return user_factory()


@pytest.fixture
def other_user(user_factory):
    return user_factory(email="other@example.com", name="Arjun")
