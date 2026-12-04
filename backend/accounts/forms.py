from django import forms
from django.contrib.auth.forms import ReadOnlyPasswordHashField

from .models import UserAccount


class UserAccountCreationForm(forms.ModelForm):
    password1 = forms.CharField(label='Password', widget=forms.PasswordInput)
    password2 = forms.CharField(label='Confirm password', widget=forms.PasswordInput)

    class Meta:
        model = UserAccount
        fields = ('phone', 'full_name', 'role', 'gender')

    def clean_password2(self):
        first = self.cleaned_data.get('password1')
        second = self.cleaned_data.get('password2')
        if first and second and first != second:
            raise forms.ValidationError('The passwords do not match.')
        return second

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password1'])
        if commit:
            user.save()
        return user


class UserAccountChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField()

    class Meta:
        model = UserAccount
        fields = '__all__'

    def clean_password(self):
        return self.initial['password']
