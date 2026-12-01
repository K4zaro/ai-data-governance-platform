from django import forms
from django.contrib.auth import get_user_model

from apps.accounts.roles import Role

from .models import DatasetAssignment


class AssignmentForm(forms.Form):
    user = forms.ModelChoiceField(
        label="Osoba",
        queryset=get_user_model().objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    role = forms.ChoiceField(
        label="Rola przy zbiorze",
        choices=DatasetAssignment.Role.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Tylko aktywne konta z rolą Właściciela lub Stewarda; dopasowanie roli
        # do grupy sprawdza serwis assign_user.
        self.fields["user"].queryset = (
            get_user_model()
            .objects.filter(
                is_active=True,
                groups__name__in=[Role.DATA_OWNER.value, Role.DATA_STEWARD.value],
            )
            .distinct()
            .order_by("username")
        )
        self.fields["user"].label_from_instance = lambda u: u.username
